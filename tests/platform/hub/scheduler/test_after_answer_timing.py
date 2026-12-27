"""U-HUB-scheduler (timing, ADR-1191, ADR-2431): the routes that left a number of sessions for the scheduler's worker
answer within 100 ms for every single request, with one session and with the heavy number, and every statement of the
worker that places them afterwards stays within 100 ms.

- `PUT /v1/tasks/{task}/placement`: `SINGLE` waiting session per request (`TRIES` requests) and `PLACEMENT_HEAVY`
  waiting sessions of the workgroup (`HEAVY_TRIES` requests). Before ADR-2431 the request re-placed them inside itself:
  #2397 measured 293.3 ms for 20 on `develop` 6b89102 (V-PR2431 of `docs/platform/hub-call-inventory`).
- `PUT /v1/me/credentials/{kind}` with a model credential of either agent program: `SINGLE` failed task per
  request and `CREDENTIAL_HEAVY` (`HEAVY_TRIES` requests). Before ADR-2431 each attempt was placed inside the
  request: 259.4 ms for 20 (V48).
  `PUT /v1/device/credentials/{owner}/{kind}` runs the same function (`model_retry.after_credential`) and is not driven.

Each request is judged by the hub's own measure (`_hub_each`, the line `hub.request ... ms=` of
`agent_hub.http.timing`), strict, no percentile. The worker is drained after each request, outside the measure, and
its statements are read from a fresh `timing.TIMINGS` under their owner `signal scheduler`: each one below 100 ms, and
every session of the group placed by it. The scenes are built through the hub's own routes; the volume is chosen,
not read from production."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import timing
from agent_hub.notifications import signals as notifications
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import model_retry
from tests.platform.hub.conftest import real_decisions
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.models.test_admin_private_access_timing import ANY_LINE, BOUND, TRIES, _hub_each, _ms
from tests.platform.hub.scheduler import access_cases
from tests.platform.hub.scheduler.access_cases import PROGRAMS, Case
from tests.platform.hub.scheduler.test_after_answer import all_offline, model_record
from tests.platform.hub.tasks.support import Desk

pytestmark = pytest.mark.timing

SINGLE = 1
"""The common case: the task whose placement a person changes waits alone; an owner who stores a model credential has
one task that failed for want of it."""
HEAVY_TRIES = 3
PLACEMENT_HEAVY = 20
"""Waiting sessions of one workgroup: a backlog of a workgroup whose devices were away (chosen, as #2397 chose it)."""
CREDENTIAL_HEAVY = 20
"""Failed tasks of one owner continued by one credential write (chosen, as #2397 chose it)."""
ROOM = {**CAPACITY, "vm_memory_budget_mib": 1 << 20, "vm_slots_total": 1000, "vm_slots_free": 1000, "pool_ready": 100}
"""Room for every session the scenes place, so each request's group is placed whole."""
HIDDEN = timedelta(days=3650)
"""How far `not_before` holds a waiting session back until its request (`scheduler.reschedule` skips it until then)."""
WORKER = "signal scheduler"
"""The owner of the worker's statements (`agent_hub.scheduler.signals._queue`)."""


@pytest.fixture
def statements(monkeypatch: pytest.MonkeyPatch) -> timing.Timings:
    """A fresh measure of the hub's statements, so only those of this test count."""
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    return found


def _groups(items: list[Any], heavy: int) -> dict[int, list[list[Any]]]:
    """`items` dealt into `TRIES` groups of `SINGLE` and `HEAVY_TRIES` groups of `heavy`."""
    first = TRIES * SINGLE
    rest = items[first:]
    return {
        SINGLE: [items[index : index + SINGLE] for index in range(0, first, SINGLE)],
        heavy: [rest[index : index + heavy] for index in range(0, HEAVY_TRIES * heavy, heavy)],
    }


def _count(heavy: int) -> int:
    return TRIES * SINGLE + HEAVY_TRIES * heavy


def _worker_statements(found: timing.Timings) -> list[timing.StatementFigures]:
    return [item for item in found.snapshot().statements if item.owner == WORKER]


def _series(
    series: list[list[Any]],
    caplog: pytest.LogCaptureFixture,
    *,
    before: Callable[[list[Any]], object],
    call: Callable[[list[Any]], object],
    after: Callable[[list[Any]], object],
) -> list[tuple[float, float]]:
    """One request per group by the hub's measure (`_hub_each`); `before` outside the measure ahead of it, then the
    workers drained and `after` checked outside it: the scheduler's, then the notification worker that decides the
    model access of each placed session (`real_decisions`), whose work a placement leaves for after it."""
    current: list[list[Any]] = [[]]
    pending = iter(series)

    def prepared() -> None:
        current[0] = next(pending)
        before(current[0])

    def checked() -> None:
        scheduler_signals.wait()
        notifications.wait()
        after(current[0])

    return _hub_each(lambda: call(current[0]), caplog, len(series), prepared, checked, line=ANY_LINE)


def _measured(
    context: Any,
    route: str,
    groups: dict[int, list[list[Any]]],
    caplog: pytest.LogCaptureFixture,
    statements: timing.Timings,
    *,
    before: Callable[[list[Any]], object],
    call: Callable[[list[Any]], object],
    after: Callable[[list[Any]], object],
) -> None:
    """Each series: one request per group by the hub's measure, the workers drained and `after` checked outside it;
    every request and every statement of the scheduler's worker below `BOUND`, each series printed with its figures
    first. The decisions of the model access a request or a placement leaves run on the real notification worker
    (`real_decisions`), as in production, not inline in the request as the test hub's default runs them."""
    measured: list[tuple[float, float]] = []
    for per_request, series in groups.items():
        with real_decisions(context):
            found = _series(series, caplog, before=before, call=call, after=after)
        worker = _worker_statements(statements)
        slowest = max(hub for hub, _client in found)
        largest = max((item.largest for item in worker), default=0.0)
        print(
            f"ADR-2431 {route} ({per_request} session(s) per request): hub {slowest * 1000:.1f} ms (slowest of"
            f" {len(found)}); worker statements so far {sum(item.count for item in worker)}, largest"
            f" {largest * 1000:.1f} ms; every request hub ms {_ms(found, 0)}, client ms {_ms(found, 1)}"
        )
        measured.extend(found)
    worker = _worker_statements(statements)
    assert worker, f"{route}: the worker ran no statement"
    over = [(item.shape.text, round(item.largest * 1000, 1)) for item in worker if item.largest >= BOUND]
    assert over == [], route
    assert all(hub < BOUND for hub, _client in measured), f"{route}: {_ms(measured, 0)} (hub)"


def _placed(desk: Desk, sessions: list[str]) -> int:
    [(count,)] = desk.rows(
        "SELECT count(*) FROM hub.session WHERE id = ANY(%s::uuid[]) AND device_id IS NOT NULL", sessions
    )
    return int(count)


@pytest.mark.timeout(900)
def test_placement_choices_answer_within_100_ms_and_leave_the_placements_to_the_worker(
    desk: Desk, caplog: pytest.LogCaptureFixture, statements: timing.Timings
) -> None:
    """`PUT /v1/tasks/{task}/placement` ("Choose automatically"): the group's waiting sessions are released
    (`not_before` cleared) before each request; the request answers and the worker places the whole group afterwards."""
    all_offline(desk)
    started = [desk.started() for _ in range(_count(PLACEMENT_HEAVY))]
    sessions = [session for _, session in started]
    held_back = desk.hub.clock() + HIDDEN
    desk.execute("UPDATE hub.session SET not_before = %s WHERE id = ANY(%s::uuid[])", held_back, sessions)
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    writer = desk.scene.writer

    def release(group: list[tuple[str, str]]) -> None:
        desk.execute("UPDATE hub.session SET not_before = NULL WHERE id = ANY(%s::uuid[])", [s for _, s in group])
        assert _placed(desk, [s for _, s in group]) == 0

    def put(group: list[tuple[str, str]]) -> None:
        response = writer.browser.put(f"/v1/tasks/{group[0][0]}/placement", json={"device_id": None, "vm_id": None})
        assert response.status_code == 200, response.text

    def placed(group: list[tuple[str, str]]) -> None:
        assert _placed(desk, [s for _, s in group]) == len(group)

    groups = _groups(started, PLACEMENT_HEAVY)
    route = "PUT /v1/tasks/{task}/placement"
    _measured(desk.hub.app.state.hub, route, groups, caplog, statements, before=release, call=put, after=placed)


@pytest.mark.timeout(900)
@pytest.mark.parametrize("case", PROGRAMS.values(), ids=PROGRAMS)
def test_model_credentials_answer_within_100_ms_and_leave_the_attempts_to_the_worker(
    desk: Desk, caplog: pytest.LogCaptureFixture, statements: timing.Timings, case: Case
) -> None:
    """`PUT /v1/me/credentials/{kind}` with a credential of either agent program: the tasks' main sessions
    failed for want of model access before they delivered their prompt (written as test data, the
    task left out of `model_retry.FAILED_SQL` until its request);
    before each request its group's tasks become `failed` and the record is sealed. The request creates the group's
    attempts waiting and answers; the worker places each afterwards."""
    # the first sessions on the scene's device, which reports their transitions; the attempts go to either device
    desk.online(desk.scene.device, ROOM)
    desk.offline(desk.scene.other_device)
    started = [access_cases.started(desk, case) for _ in range(_count(CREDENTIAL_HEAVY))]
    for _task, session in started:
        desk.walk(session, "vm_assigning")
    desk.online(desk.scene.other_device, ROOM)
    desk.execute(
        "UPDATE hub.session SET state = 'failed', state_reason = %s WHERE id = ANY(%s::uuid[])",
        case.reason,
        [session for _, session in started],
    )
    access_cases.lacking(desk, case, *(session for _, session in started))
    writer = desk.scene.writer
    record = uuid7()
    stored = [0]
    prepared: list[dict[str, Any]] = []

    def attempts(group: list[tuple[str, str]], *, placed: bool) -> int:
        [(count,)] = desk.rows(
            "SELECT count(*) FROM hub.session s JOIN hub.session_transition t ON t.session_id = s.id AND t.seq = 1"
            " WHERE s.task_id = ANY(%s::uuid[]) AND t.reason = %s AND (s.device_id IS NOT NULL) = %s",
            [task for task, _ in group],
            model_retry.REASON,
            placed,
        )
        return int(count)

    def failed(group: list[tuple[str, str]]) -> None:
        desk.hub.clock.advance(1)
        desk.execute(
            "UPDATE hub.task SET state = 'failed', state_reason = %s WHERE id = ANY(%s::uuid[])",
            case.reason,
            [task for task, _ in group],
        )
        prepared[:] = [model_record(desk, record, stored[0] + 1, case.kind)]

    def put(_group: list[tuple[str, str]]) -> None:
        body = {"record": prepared[0], "expected_version": stored[0]}
        response = writer.browser.put(f"/v1/me/credentials/{case.kind}", json=body)
        assert response.status_code == 200, response.text
        stored[0] += 1

    def continued(group: list[tuple[str, str]]) -> None:
        assert attempts(group, placed=True) == len(group)
        assert attempts(group, placed=False) == 0

    groups = _groups(started, CREDENTIAL_HEAVY)
    route = f"PUT /v1/me/credentials/{case.kind}"
    _measured(desk.hub.app.state.hub, route, groups, caplog, statements, before=failed, call=put, after=continued)
