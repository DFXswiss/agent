"""U-HUB-contexts (timing, ADR-1191, ADR-608, ADR-2431): a report of `POST /v1/device/pr-watch` whose conflict
notices start new main sessions answers within the maximum for every single request, with one item and with the report's
bound of `watch.ITEMS_MAX` items, and every statement of the scheduler's worker that places the started sessions
afterwards stays within the maximum.

Before ADR-2431 each start was placed inside the request (`watch._start`, `load.decide`): #2397 measured 1,469.4 ms
for 100 items on `develop` 6b89102 (V17 of `docs/platform/hub-call-inventory`). A start is now created waiting
(`core.AFTER_ANSWER`) and the worker places it right after the answer, by the rule of `scheduler.reschedule`; a report
starts at most `watch.STARTS_PER_REPORT` tasks among those the conditions of a start admit (`watch._startable`), and the
notices of the others are kept and answered `waits`.

Each task of the scene has a device link of its working session's own pull request, then the session ended. `SINGLE`
item in `TRIES` requests, each a task whose session `stopped` without a person's stop, so its conflict notice starts the
task's next main session (`watch._wake`). `WATCH_HEAVY` items in `HEAVY_TRIES` requests, each with `REFUSED` tasks the
conditions refuse ahead of `STARTS_PER_REPORT` such tasks in the order of the items (defect 1 of Review 1 at 03edd84:
the refused ones must take no place of the bound, so the startable ones start in the same report). Every request is
judged by the hub's own measure (`_hub_each`), strict; the worker is drained after each request, outside the measure,
and its statements are read under their owner `signal scheduler` from a fresh `timing.TIMINGS`. The volume is the
report's own bound; the scene is built through the hub's own routes, the refusals written as test data."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import watch
from agent_hub.crypto import context as crypto
from agent_hub.crypto.ids import uuid7
from agent_hub.http import timing
from agent_hub.sessions import model_kinds, recovery
from agent_hub.sessions.taskstate import TaskRow
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import WK, Checkpoints
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_links import sealed
from tests.platform.hub.contexts.test_pr_watch import KEY, NOTICE, TARGET
from tests.platform.hub.models.test_admin_private_access_timing import TRIES
from tests.platform.hub.scheduler.test_after_answer import MODEL_KIND, model_record
from tests.platform.hub.scheduler.test_after_answer_timing import HEAVY_TRIES, ROOM, _measured

pytestmark = [without_auto_fix, pytest.mark.timing]

SINGLE = 1
"""The common case: a report names one conflict of a task whose session ended."""
WATCH_HEAVY = watch.ITEMS_MAX
"""The report's own bound (`watch.ITEMS_MAX`), the only bound of the route."""
REFUSED = WATCH_HEAVY - watch.STARTS_PER_REPORT
"""The tasks of a heavy report the conditions of a start refuse, ahead of the startable ones. Each is the refusal that
reads the most (`watch._startable`): its session failed for want of model access, a failure HOT-51 answers while the
owner holds a model credential (which the scene's owner does), so HOT-51's own decision is taken in full - the facts of
`recovery._applies` and HOT-51's count of attempts (`recovery.ATTEMPT_NUMBER_SQL`), all from the report's one statement
(`watch.start_facts`; hint 3 of Review 1 at 8c3b007: no statement per such task, `recovery.attempt_number` is never
called) - and refuses it, since HOT-51 gave up on the task (its own attempt `recovery.MAX_ATTEMPTS` failed)."""


@pytest.fixture
def statements(monkeypatch: pytest.MonkeyPatch) -> timing.Timings:
    """A fresh measure of the hub's statements, so only those of this test count."""
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    return found


def _ended(checkpoints: Checkpoints, count: int) -> list[tuple[str, str, str]]:
    """`count` tasks with a working session on the device and a device link of it, the session then `stopped`;
    `(task, session, tag)` each."""
    desk = checkpoints.outbox.desk
    key = crypto.pr_link_key(WK)
    linked = []
    for number in range(1000, 1000 + count):
        task, session = checkpoints.outbox.session()
        tag = crypto.pr_link_tag(key, "example-org/example-repo", number)
        assert device_link(checkpoints, session, tag=tag, sealed=sealed(task, f"device:{session}", tag=tag))[0] == 200
        linked.append((task, session, tag))
    desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = ANY(%s::uuid[])", [s for _, s, _ in linked])
    return linked


def _given_up(checkpoints: Checkpoints, sessions: list[str]) -> None:
    """The sessions failed for want of model access as HOT-51's attempt `recovery.MAX_ATTEMPTS` (`REFUSED`), written as
    test data: the scene's sessions have no transition yet, so each gets its first one, `requested` with HOT-51's
    reason, as HOT-51's attempt is created (`recovery.start`)."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "UPDATE hub.session SET state = 'failed', state_reason = %s, recovery_attempt = %s WHERE id = ANY(%s::uuid[])",
        model_kinds.REASONS[0],
        recovery.MAX_ATTEMPTS,
        sessions,
    )
    desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
        " SELECT id, 1, 'requested', %s, %s, %s FROM unnest(%s::uuid[]) k(id)",
        recovery.REASON,
        desk.hub.clock(),
        desk.hub.clock(),
        sessions,
    )


@pytest.mark.timeout(900)
def test_conflict_reports_answer_within_the_maximum_and_leave_the_starts_to_the_worker(
    checkpoints: Checkpoints,
    caplog: pytest.LogCaptureFixture,
    statements: timing.Timings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = checkpoints.outbox.desk
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    wg = str(desk.wg)
    # the owner's model credential, stored before any session failed (so the write continues no task)
    stored = desk.scene.writer.browser.put(
        f"/v1/me/credentials/{MODEL_KIND}", json={"record": model_record(desk, uuid7(), 1), "expected_version": 0}
    )
    assert stored.status_code == 200, stored.text
    linked = _ended(checkpoints, TRIES * SINGLE + HEAVY_TRIES * WATCH_HEAVY)
    first = TRIES * SINGLE
    rest = linked[first:]
    groups = {
        SINGLE: [linked[index : index + SINGLE] for index in range(0, first, SINGLE)],
        WATCH_HEAVY: [rest[index : index + WATCH_HEAVY] for index in range(0, HEAVY_TRIES * WATCH_HEAVY, WATCH_HEAVY)],
    }
    _given_up(checkpoints, [session for group in groups[WATCH_HEAVY] for _, session, _ in group[:REFUSED]])
    [(credentials,)] = desk.rows(
        "SELECT count(DISTINCT t.id) FROM hub.task t JOIN hub.credential c ON c.owner_id = t.owner_id"
        " WHERE t.id = ANY(%s::uuid[]) AND c.kind = %s",
        [task for task, _, _ in linked],
        MODEL_KIND,
    )
    assert credentials == len(linked), credentials
    # each refusal is HOT-51's own decision read in full: the failure applies, and HOT-51 gave up on the task
    probe_task, probe, _tag = groups[WATCH_HEAVY][0][0]
    with desk.hub.pool.connection() as connection:
        [probe_row] = connection.execute(
            "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s", (probe_task,)
        ).fetchall()
        task_row = TaskRow(*probe_row)
        assert recovery._applies(connection, task_row, UUID(probe), model_kinds.REASONS[0], desk.hub.clock())
        assert recovery.attempt_number(connection, task_row.id) == recovery.MAX_ATTEMPTS + 1
    # the reports never count HOT-51's attempts statement by statement: the count is part of their one read
    counted: list[UUID] = []
    real_count = recovery.attempt_number

    def count(connection: Any, task_id: UUID) -> int:
        counted.append(task_id)
        return real_count(connection, task_id)

    monkeypatch.setattr(recovery, "attempt_number", count)
    answers: list[Any] = []

    def ticked(_group: list[tuple[str, str, str]]) -> None:
        # the device's next tick: one second later (as `test_pr_watch.report`), both devices' heartbeats fresh
        desk.hub.clock.advance(1)
        desk.online(desk.scene.device, ROOM)
        desk.online(desk.scene.other_device, ROOM)

    def report(group: list[tuple[str, str, str]]) -> None:
        items = [
            {"wg_id": wg, "epoch": 1, "tag": tag, "state": "conflict", "conflict_key": KEY, "notice": NOTICE}
            for _task, _session, tag in group
        ]
        response = checkpoints.client().post(TARGET, json={"items": items})
        assert response.status_code == 200, response.text
        answers[:] = [response.json()]

    def started(group: list[tuple[str, str, str]]) -> None:
        refused = 0 if len(group) == SINGLE else REFUSED
        starts = len(group) - refused
        wakes = [item.get("wake") for item in answers[0]["items"]]
        assert wakes == ["waits"] * refused + ["started"] * starts, answers[0]
        # the startable tasks' new main sessions, each one placed by the worker; the refused ones' notices wait, kept
        found = desk.rows(
            "SELECT device_id IS NOT NULL, count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND depth = 0"
            " AND state NOT IN ('stopped', 'failed') GROUP BY 1",
            [task for task, _, _ in group],
        )
        assert found == [(True, starts)], found
        [(kept,)] = desk.rows(
            "SELECT count(*) FROM hub.pr_link_notice WHERE task_id = ANY(%s::uuid[])", [task for task, _, _ in group]
        )
        assert kept == len(group), kept

    route = "POST /v1/device/pr-watch"
    _measured(desk.hub.app.state.hub, route, groups, caplog, statements, before=ticked, call=report, after=started)
    assert counted == []
