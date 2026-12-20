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

from agent_hub.reports import projection
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.orgs.support import World
from tests.platform.hub.reports.support import burndown, burnup, created, flow, later, velocity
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
        refused = get(desk, path, reader, **params)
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
