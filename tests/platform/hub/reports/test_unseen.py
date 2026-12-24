"""U-HUB-reports (ADR-906 section 7; section 12, invariant 2; work package WM-12): no report tells of the tasks the
reader cannot read.

The case is built three times - k = 0, 1 and 48 tasks (50 in the topic) of a workgroup the reader cannot read, in the
same sprint and topic as the reader's own tasks, half of them completed, with points and an estimate -, each time in a
fresh organization, and the reader fetches the five reports: the burndown and the burnup of the sprint while it runs
and after its completion, the velocity of its board, the cumulative flow and created against resolved of its topic,
in UTC and in another zone. After the normalisation (IDs by their first appearance, times) the three are equal byte
for byte. With k = 0 the reader reads every workgroup of the scope and the report reads the rows of all workgroups;
with k > 0 it reads the reader's workgroup alone - the two ways give the same answer.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from agent_hub.reports import projection, view
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.orgs.support import World
from tests.platform.hub.reports.support import burndown, burnup, created, flow, later, report, velocity
from tests.platform.hub.sprints.support import act, fields, get, in_topic, ok, planned, scrum, second_wg, sprint_of
from tests.platform.hub.tasks.support import Desk

COUNTS = (0, 1, 48)
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z")
WINDOW: dict[str, Any] = {"from": "2026-11-20", "to": "2026-11-23"}


def _normal(value: Any) -> str:
    text = TIME_RE.sub("T", json.dumps(value, sort_keys=True))
    seen: dict[str, str] = {}
    return UUID_RE.sub(lambda match: seen.setdefault(match.group(0), f"id{len(seen)}"), text)


def _fetch(desk: Desk, k: int) -> list[Any]:
    reader, admin = desk.scene.writer, desk.scene.admin
    board, topic_id = scrum(desk, unit="points")
    sprint = sprint_of(desk, board)
    own = in_topic(desk, topic_id, 3)
    planned(desk, own[0], sprint, points=2)
    planned(desk, own[1], sprint, points=3)
    hidden = second_wg(desk)
    unseen = in_topic(desk, topic_id, max(k, 50 if k else 0), wg=hidden, actor=admin)
    for task in unseen[:k]:
        planned(desk, task, sprint, admin, points=7, estimate_seconds=3600)
    ok(act(desk, sprint, "start", start_date="2026-11-21", end_date="2026-11-27"))
    assert fields(desk, own[1], {"status": "completed"}).status_code == 200
    for index, task in enumerate(unseen):
        if index % 2:
            assert fields(desk, task, {"status": "completed"}, actor=admin).status_code == 200
    later(desk)
    assert fields(desk, own[2], {"status": "inProgress"}).status_code == 200
    taken: list[Any] = []
    for zone in ("UTC", "Asia/Kathmandu"):
        taken.append(burndown(desk, sprint, reader, tz=zone))
        taken.append(burnup(desk, sprint, reader, tz=zone))
        taken.append(flow(desk, topic_id, reader, tz=zone, **WINDOW))
        taken.append(created(desk, topic_id, reader, tz=zone, **WINDOW))
    # refusals depend on the request alone: a day outside the sprint, a window too long, a page bound
    for path, params in (
        (f"/sprints/{sprint}/reports/burndown", {"from": "2026-11-28"}),
        (f"/topics/{topic_id}/reports/cumulative-flow", {"from": "2026-01-01", "to": "2026-12-31"}),
        (f"/boards/{board}/reports/velocity", {"limit": "21"}),
    ):
        # out of the request contract on purpose (a limit over 20), so the client does not check the request
        refused = reader.browser.get(f"/v1/orgs/{desk.org}{path}", params=params, extensions={"contract": False})
        taken.append([refused.status_code, refused.json()])
    following = sprint_of(desk, board)
    ok(act(desk, sprint, "complete", reader, to_sprint_id=following))
    taken.append(burndown(desk, sprint, reader))
    taken.append(burnup(desk, sprint, reader))
    taken.append(velocity(desk, board, reader))
    # during a rebuild: right after the reset, before the job projected anything, and after it caught up again
    with desk.hub.pool.connection() as connection:
        projection.reset(connection, desk.hub.clock())
    taken.append(ok(get(desk, f"/topics/{topic_id}/reports/created-resolved", reader, **WINDOW))["report"])
    taken.append(ok(get(desk, f"/sprints/{sprint}/reports/burnup", reader))["report"])
    taken.append(created(desk, topic_id, reader, **WINDOW))
    taken.append(burnup(desk, sprint, reader))
    return taken


def test_no_report_tells_of_unseen_tasks(world: World) -> None:
    found = []
    for k in COUNTS:
        world.hub.clock._now = FIXED_NOW  # every case on the same days
        desk = Desk.build(world)
        found.append(_normal(_fetch(desk, k)))
    for other in found[1:]:
        if other != found[0]:
            at = next(index for index, (a, b) in enumerate(zip(found[0], other, strict=False)) if a != b)
            raise AssertionError(
                f"differs at {at}: {found[0][at - 300 : at + 200]!r} != {other[at - 300 : at + 200]!r}"
            )
    assert '"committed": 5' in found[0]


def test_the_freshness_tells_nothing_of_unseen_activity(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """k = 0, 1 and 50 unseen tasks enter the topic after the job stood at the head; one step of at most 5 applied rows
    among at most 5 scanned ones (`APPLY_ROWS`, `SCAN_ROWS`) leaves the job behind those of k = 50 - and the answers,
    `projected_at` and `current` included, are the same for every k."""
    monkeypatch.setattr(projection, "APPLY_ROWS", 5)
    monkeypatch.setattr(projection, "SCAN_ROWS", 5)
    found = []
    for k in (*COUNTS[:2], 50):
        world.hub.clock._now = FIXED_NOW
        desk = Desk.build(world)
        reader, admin = desk.scene.writer, desk.scene.admin
        topic_id = scrum(desk, unit="points")[1]
        in_topic(desk, topic_id, 2)
        hidden = second_wg(desk)
        in_topic(desk, topic_id, 1, wg=hidden, actor=admin)  # the scope has rows of the unseen workgroup in every case
        created(desk, topic_id, reader, **WINDOW)
        desk.hub.clock.advance(10)
        if k:
            in_topic(desk, topic_id, k, wg=hidden, actor=admin)
        with desk.hub.pool.connection() as connection:
            projection.step(connection, desk.hub.clock())
        answer = ok(get(desk, f"/topics/{topic_id}/reports/created-resolved", reader, **WINDOW))["report"]
        found.append((answer["projected_at"], answer["current"], _normal(answer)))
    assert found[0] == found[1] == found[2]
    assert found[0][:2] == ("2026-11-21T12:00:10.123Z", True)


@pytest.mark.parametrize("route", ["cumulative-flow", "created-resolved", "burndown", "burnup"])
def test_a_step_between_the_scope_and_the_rows_is_not_seen(
    world: World, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """The workgroups of the scope and the rows summed over them come from one snapshot: a step of the job that commits
    the first row of a workgroup the reader cannot read right after the reader's workgroups were read changes nothing
    of the answer (without the snapshot the summed row of all workgroups would be read, with the unseen task). Each of
    the four routes that read a scope's rows, each on a scope that held the reader's workgroup alone; the velocity sums
    the rows of the reader's workgroups and reads no row of all workgroups."""
    desk = Desk.build(world)
    reader, admin = desk.scene.writer, desk.scene.admin
    board, topic_id = scrum(desk, unit="points")
    sprint = sprint_of(desk, board)
    own = in_topic(desk, topic_id, 1)
    planned(desk, own[0], sprint, points=2)
    ok(act(desk, sprint, "start", start_date="2026-11-21", end_date="2026-11-27"))
    on_topic = route in ("cumulative-flow", "created-resolved")
    scope = topic_id if on_topic else sprint
    path = f"/topics/{topic_id}/reports/{route}" if on_topic else f"/sprints/{sprint}/reports/{route}"
    params = WINDOW if on_topic else {}
    before = report(desk, path, reader, **params)  # projected: the scope holds the reader's workgroup alone
    original = view._scope_wgs

    def between(*args: Any) -> Any:
        found = original(*args)
        with desk.hub.pool.connection() as other:
            while projection.step(other, desk.hub.clock()):
                pass
        return found

    monkeypatch.setattr(view, "_scope_wgs", between)
    in_scope = "SELECT count(*) FROM hub.report_scope_wg WHERE scope_id = %s"
    # an unseen task enters the topic and the sprint; its first rows are committed between the two statements
    (unseen,) = in_topic(desk, topic_id, 1, wg=second_wg(desk), actor=admin)
    planned(desk, unseen, sprint, admin, points=7)
    during = ok(get(desk, path, reader, **params))["report"]
    assert desk.rows(in_scope, scope) == [(2,)]  # the step did commit the unseen workgroup's first row
    assert during["figures"] == before["figures"]
    assert _normal(during["days"]) == _normal(before["days"])
