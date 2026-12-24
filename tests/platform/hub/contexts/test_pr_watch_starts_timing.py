"""U-HUB-contexts (timing, ADR-1191, ADR-608, ADR-2431): a report of `POST /v1/device/pr-watch` whose conflict
notices start new main sessions answers within 100 ms for every single request, with one item and with the report's
bound of `watch.ITEMS_MAX` items, and every statement of the scheduler's worker that places the started sessions
afterwards stays within 100 ms.

Before ADR-2431 each start was placed inside the request (`watch._start`, `load.decide`): #2397 measured 1,469.4 ms
for 100 items on `develop` 6b89102 (V17 of `docs/platform/hub-call-inventory`). A start is now created waiting
(`core.AFTER_ANSWER`) and the worker places it right after the answer, by the rule of `scheduler.reschedule`; a report
starts at most `watch.STARTS_PER_REPORT` tasks, and the notices of the others are kept and answered `waits` for the
device's next report (the creation alone took about 600 ms for 100 starts).

Each task of the scene has a device link of its working session's own pull request, then the session `stopped` without
a person's stop, so a conflict notice of the link starts the task's next main session (`watch._wake`). `SINGLE` item in
`TRIES` requests and `WATCH_HEAVY` items in `HEAVY_TRIES` requests, each judged by the hub's own measure (`_hub_each`),
strict; the worker is drained after each request, outside the measure, and its statements are read under their owner
`signal scheduler` from a fresh `timing.TIMINGS`. The volume is the report's own bound; the scene is built through the
hub's own routes."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.contexts import watch
from agent_hub.crypto import context as crypto
from agent_hub.http import timing
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import WK, Checkpoints
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_links import sealed
from tests.platform.hub.contexts.test_pr_watch import KEY, NOTICE, TARGET
from tests.platform.hub.models.test_admin_private_access_timing import TRIES
from tests.platform.hub.scheduler.test_after_answer_timing import HEAVY_TRIES, ROOM, _measured

pytestmark = [without_auto_fix, pytest.mark.timing]

SINGLE = 1
"""The common case: a report names one conflict of a task whose session ended."""
WATCH_HEAVY = watch.ITEMS_MAX
"""The report's own bound (`watch.ITEMS_MAX`), the only bound of the route."""


@pytest.fixture
def statements(monkeypatch: pytest.MonkeyPatch) -> timing.Timings:
    """A fresh measure of the hub's statements, so only those of this test count."""
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    return found


def _ended(checkpoints: Checkpoints, count: int) -> list[tuple[str, str]]:
    """`count` tasks with a working session on the device and a device link of it, the session then `stopped`;
    `(task, tag)` each."""
    desk = checkpoints.outbox.desk
    key = crypto.pr_link_key(WK)
    linked, sessions = [], []
    for number in range(1000, 1000 + count):
        task, session = checkpoints.outbox.session()
        tag = crypto.pr_link_tag(key, "example-org/example-repo", number)
        assert device_link(checkpoints, session, tag=tag, sealed=sealed(task, f"device:{session}", tag=tag))[0] == 200
        linked.append((task, tag))
        sessions.append(session)
    desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = ANY(%s::uuid[])", sessions)
    return linked


@pytest.mark.timeout(900)
def test_conflict_reports_answer_within_100_ms_and_leave_the_starts_to_the_worker(
    checkpoints: Checkpoints, caplog: pytest.LogCaptureFixture, statements: timing.Timings
) -> None:
    desk = checkpoints.outbox.desk
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    wg = str(desk.wg)
    linked = _ended(checkpoints, TRIES * SINGLE + HEAVY_TRIES * WATCH_HEAVY)
    first = TRIES * SINGLE
    rest = linked[first:]
    groups = {
        SINGLE: [linked[index : index + SINGLE] for index in range(0, first, SINGLE)],
        WATCH_HEAVY: [rest[index : index + WATCH_HEAVY] for index in range(0, HEAVY_TRIES * WATCH_HEAVY, WATCH_HEAVY)],
    }
    answers: list[Any] = []

    def ticked(_group: list[tuple[str, str]]) -> None:
        # the device's next tick: one second later (as `test_pr_watch.report`), both devices' heartbeats fresh
        desk.hub.clock.advance(1)
        desk.online(desk.scene.device, ROOM)
        desk.online(desk.scene.other_device, ROOM)

    def report(group: list[tuple[str, str]]) -> None:
        items = [
            {"wg_id": wg, "epoch": 1, "tag": tag, "state": "conflict", "conflict_key": KEY, "notice": NOTICE}
            for _task, tag in group
        ]
        response = checkpoints.client().post(TARGET, json={"items": items})
        assert response.status_code == 200, response.text
        answers[:] = [response.json()]

    def started(group: list[tuple[str, str]]) -> None:
        starts = min(len(group), watch.STARTS_PER_REPORT)
        wakes = [item.get("wake") for item in answers[0]["items"]]
        assert wakes == ["started"] * starts + ["waits"] * (len(group) - starts), answers[0]
        # the first tasks' new main sessions, each one placed by the worker; the others' notices wait, kept
        found = desk.rows(
            "SELECT device_id IS NOT NULL, count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND depth = 0"
            " AND state <> 'stopped' GROUP BY 1",
            [task for task, _ in group],
        )
        assert found == [(True, starts)], found
        [(kept,)] = desk.rows(
            "SELECT count(*) FROM hub.pr_link_notice WHERE task_id = ANY(%s::uuid[])", [task for task, _ in group]
        )
        assert kept == len(group), kept

    route = "POST /v1/device/pr-watch"
    _measured(desk.hub.app.state.hub, route, groups, caplog, statements, before=ticked, call=report, after=started)
