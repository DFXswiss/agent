"""U-HUB-sprints (ADR-906 section 4; section 12, invariants 1 and 2; work package WM-07): nothing a reader fetches of a
sprint, its board or its backlog tells of the tasks the reader cannot read - also not completing or archiving a sprint
that holds them, which moves them all (the container rule).

The case is built three times - k = 0, 1 and 48 tasks of a workgroup the reader cannot read in the same sprint, half
of them completed -, each time in a fresh organization, and everything the reader fetches is taken: the backlog with
both parts page by page, sprint health, the board of the sprint with every column's cards, the list of the board's
sprints and the sprint, the answers of completing the sprint into the next one and of archiving that one, and the
reader's task rows with their per-reader parts. After the normalisation the three are equal byte for byte.

Normalised: IDs by their first appearance (every case has its own organization), times, cursors (they name a task by
its ID), the task's `#<number>` (the first exception of invariant 2), and a column's WIP count with its mark - the
exception of a bound, over every task of the sprint the board shows. The refusal at the capacity of a sprint is the
other decided exception and is not fetched here (`test_planning.py`).
"""

from __future__ import annotations

import json
import re
from typing import Any

from tests.platform.hub.orgs.support import World
from tests.platform.hub.sprints.support import (
    act,
    active,
    backlog,
    fields,
    get,
    health,
    in_topic,
    ok,
    planned,
    scrum,
    second_wg,
    sprint_of,
)
from tests.platform.hub.tasks.support import Desk

COUNTS = (0, 1, 48)
"""48: the most unseen tasks the sprint takes beside the reader's own two (`CAPACITY` 50)."""
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z")
SKIPPED = ("number", "wip_count", "over_limit", "next_cursor")


def _normal(value: Any) -> str:
    """The answers with IDs by their first appearance, times and the decided exceptions replaced."""

    def strip(node: Any) -> Any:
        if isinstance(node, dict):
            return {key: ("*" if key in SKIPPED and item is not None else strip(item)) for key, item in node.items()}
        if isinstance(node, list):
            return [strip(item) for item in node]
        return node

    text = json.dumps(strip(value), sort_keys=True)
    text = TIME_RE.sub("T", text)
    seen: dict[str, str] = {}
    return UUID_RE.sub(lambda match: seen.setdefault(match.group(0), f"id{len(seen)}"), text)


def _fetch(desk: Desk, k: int) -> list[Any]:
    reader, admin = desk.scene.writer, desk.scene.admin
    board, topic_id = scrum(desk, unit="points")
    sprint, following = active(desk, board), sprint_of(desk, board)
    own = in_topic(desk, topic_id, 3)
    planned(desk, own[0], sprint, points=2)
    planned(desk, own[1], sprint, points=3)
    assert fields(desk, own[1], {"status": "completed"}).status_code == 200
    assert fields(desk, own[2], {"points": 5}).status_code == 200
    hidden = second_wg(desk)
    for index, task in enumerate(in_topic(desk, topic_id, k, wg=hidden, actor=admin)):
        planned(desk, task, sprint, admin, points=7)
        if index % 2:
            assert fields(desk, task, {"status": "completed"}, actor=admin).status_code == 200
    taken: list[Any] = []

    def pages(path: str, **params: Any) -> None:
        page = ok(get(desk, path, reader, limit="2", **params))
        taken.append(page)
        while page["next_cursor"] is not None:
            page = ok(get(desk, path, reader, limit="2", cursor=page["next_cursor"], **params))
            taken.append(page)

    taken.append(backlog(desk, board, reader))
    pages(f"/boards/{board}/backlog/tasks", sprint=sprint)
    pages(f"/boards/{board}/backlog/tasks")
    taken.append(health(desk, sprint, reader, tz="Europe/Zurich"))
    view = ok(get(desk, f"/boards/{board}/view", reader))
    taken.append(view)
    for column in view["columns"]:
        pages(f"/boards/{board}/columns/{column['column_id']}/cards")
    taken.append(ok(get(desk, f"/boards/{board}/sprints", reader)))
    taken.append(ok(get(desk, f"/sprints/{sprint}", reader)))
    taken += [ok(reader.browser.get(f"/v1/tasks/{task}")) for task in own]
    # the container rule: completing moves every open task, the unseen ones to the backlog; the answer counts none
    taken.append(ok(act(desk, sprint, "complete", reader, to_sprint_id=following)))
    taken.append(backlog(desk, board, reader))
    taken.append(health(desk, sprint, reader))
    taken.append(ok(act(desk, following, "archive", reader)))
    taken.append(backlog(desk, board, reader))
    return taken


def test_nothing_of_a_sprint_tells_of_unseen_tasks(world: World) -> None:
    found = []
    for k in COUNTS:
        desk = Desk.build(world)
        found.append(_normal(_fetch(desk, k)))
    for other in found[1:]:
        if other != found[0]:
            at = next(index for index, (a, b) in enumerate(zip(found[0], other, strict=False)) if a != b)
            raise AssertionError(
                f"differs at {at}: {found[0][at - 300 : at + 200]!r} != {other[at - 300 : at + 200]!r}"
            )
