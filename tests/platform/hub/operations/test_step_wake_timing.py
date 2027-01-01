"""E-87 / ADR-1191 for the wakes of a task (ADR-4685): the two calls that write them under the global audit lock answer
within the maximum (`BOUND_MS`), each single request and each of its statements, at a volume beyond production's.

- `POST /v1/tasks/{task}/prompts` of a task whose main session ended with `CARRIED` open wakes: the hub creates the next
  main session, which takes all of them over (`agent_hub.notifications.steps.carry`).
- `POST /v1/device/outbox` with the ends of `ENDS` operations of a resting main session, each of which writes its wake
  (`steps.operation_ended`).

The volume, seeded as marked fixture setup (`tests/platform/hub/statement_budget.py`): `EARLIER` ended main sessions of
the measured task and `PINGS` pings, a part of them of those sessions, all delivered but every hundredth, which the hub
gave up. The figures are the hub's own (`agent_hub.http.timing`), so the placement of the new session, which the
scheduler's worker does after the answer, is not part of them; they go to the job summary and to the log.

Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import logging
import re

import pytest

from agent_hub.http import timing
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.events.support import Json
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_step_wake import later, main_of, newest_main, rest, step_of
from tests.platform.hub.operations.test_task_todos_timing import BOUND_MS, V7
from tests.platform.hub.outbox.support import item
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

PROMPT = "POST /v1/tasks/{task}/prompts"
OUTBOX = "POST /v1/device/outbox"
RUNS = 15
CARRIED = 100
"""Open wakes of the ended main session, far more than one task ever waited for."""
ENDS = 10
EARLIER = 200
PINGS = 200_000
_EARLIER = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
    " SELECT md5('earlier-' || n)::uuid, task_id, org_id, wg_id, owner_id, device_id, 0, 'stopped',"
    " created_at - make_interval(secs => n) FROM hub.session CROSS JOIN generate_series(1, %(earlier)s) n"
    " WHERE id = %(session)s"
)
_PINGS = (
    "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, attempts, next_at, delivered_at,"
    " gave_up_at, gave_up_reason)"
    f" SELECT {V7}, md5('earlier-' || 1 + n %% 20000)::uuid, 'operation.finished', NULL, {V7}::text,"
    " %(now)s - make_interval(secs => n), 1, NULL,"
    " CASE WHEN n %% 100 <> 0 THEN %(now)s::timestamptz END,"
    " CASE WHEN n %% 100 = 0 THEN %(now)s::timestamptz END, CASE WHEN n %% 100 = 0 THEN 'undelivered' END"
    " FROM generate_series(1, %(pings)s) n"
)
_OPEN = (
    "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, attempts, next_at)"
    f" SELECT {V7}, %s, 'operation.finished', NULL, {V7}::text, %s, 1, 'infinity' FROM generate_series(1, %s)"
)


@pytest.fixture
def seeded(ops: Ops) -> tuple[str, str]:
    """The measured task and its working main session, beside the volume of the module docstring."""
    task, session = main_of(ops)
    values = {"session": session, "earlier": EARLIER, "now": ops.hub.clock(), "pings": PINGS}
    with statement_budget.fixture_setup("seeded"), ops.hub.pool.connection() as connection:
        with connection.transaction():
            connection.execute(_EARLIER, values)
            connection.execute(_PINGS, values)
        connection.execute("ANALYZE hub.session, hub.session_ping")
    return task, session


def _ends(ops: Ops, session: str) -> None:
    """One push with the results and the ends of `ENDS` operations of the session, which rests."""
    operations = [step_of(ops, session) for _ in range(ENDS)]
    rest(ops, session)
    items: list[Json] = []
    for operation in operations:
        event = ops.scene.wg_event(ops.device, "operation.result", ref=operation)
        seq = ops.outbox.position() + 1 + len(items)
        items.append(ops.outbox.event(seq, event))
        end = {"operation_id": operation, "state": "succeeded", "at": ops.outbox.now(-0.01)}
        items.append(item(seq + 1, "operation_transition", {**end, "result_event_id": event["header"]["id"]}))
    statuses = ops.outbox.statuses(*items)
    assert all(status == "ok" for _seq, status, _error in statuses), statuses


def _open(ops: Ops, session: str) -> int:
    [(count,)] = ops.desk.rows(
        "SELECT count(*) FROM hub.session_ping WHERE session_id = %s AND next_at IS NOT NULL", session
    )
    return int(count)


@pytest.mark.timing
def test_the_wakes_of_a_task_are_written_within_the_maximum_at_volume(
    ops: Ops,
    seeded: tuple[str, str],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    task, session = seeded
    quiet(migrated_db, "hub.session", "hub.session_ping")
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    with caplog.at_level(logging.INFO, logger=timing.LOGGER):
        for _run in range(RUNS):
            later(ops, 1)
            _ends(ops, session)
            assert _open(ops, session) == ENDS
            ops.desk.transition(session, "stopped")
            later(ops, 1)
            ops.desk.execute(_OPEN, session, ops.hub.clock(), CARRIED)
            assert ops.desk.prompt(ops.scene.writer, task).status_code < 300
            following = newest_main(ops, task)
            assert following != session
            assert (_open(ops, session), _open(ops, following)) == (0, CARRIED + ENDS)
            session = following
            ops.scene.sessions[session] = (task, ops.desk.wg)
            ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.device.id, session)
            ops.desk.execute("UPDATE hub.session_ping SET next_at = NULL WHERE session_id = %s", session)
            ops.desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    messages = [found.getMessage() for found in caplog.records if found.name == timing.LOGGER]
    kept = figures.snapshot().statements
    over = []
    for call in (PROMPT, OUTBOX):
        method, route = call.split(" ", 1)
        line = re.compile(rf"hub\.request method={method} route={re.escape(route)} kind=\w+ status=\d+ ms=([0-9.]+)")
        requests = [float(hit[1]) for message in messages if (hit := line.search(message))]
        assert len(requests) >= RUNS, call
        longest = max((statement for statement in kept if statement.owner == call), key=lambda found: found.largest)
        text = (
            f"E-87 {call} (wakes of a task): {len(requests)} requests, slowest {max(requests):.1f} ms,"
            f" longest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})"
        )
        print(text)  # `pytest -s`
        job_summary(text)
        if max(*requests, longest.largest * 1000) > BOUND_MS:
            over.append(text)
    assert not over, over
