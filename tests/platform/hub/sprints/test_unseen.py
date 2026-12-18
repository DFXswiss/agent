"""U-HUB-sprints (ADR-906 section 4; section 12, invariants 1 and 2; work package WM-07): nothing a reader fetches of a
sprint, its board or its backlog tells of the tasks the reader cannot read - also not completing or archiving a sprint
that holds them, which moves them all (the container rule).

The case is built three times - k = 0, 1 and 48 tasks of a workgroup the reader cannot read in the same sprint, half
of them completed -, each time in a fresh organization, and everything the reader fetches is taken: the backlog with
both parts page by page, sprint health, the board of the sprint with every column's cards, the list of the board's
sprints and the sprint, the answers of completing the sprint into the next one and of archiving that one, the
reader's task rows with their per-reader parts, and the audit rows the reader lists (the reader acted: its own actions
are listed). After the normalisation the three are equal byte for byte; and each act wrote the same number of audit
rows, its rows of moved tasks filled up to `CAPACITY`, so their places (`seq`) tell nothing either.

Normalised: IDs by their first appearance (every case has its own organization), times, cursors (they name a task by
its ID), the task's `#<number>` (the first exception of invariant 2), and a column's WIP count with its mark - the
exception of a bound, over every task of the sprint the board shows. The refusal at the capacity of a sprint is the
other decided exception and is not fetched here (`test_planning.py`).
"""

from __future__ import annotations

import json
import re
from typing import Any

from agent_hub.workplan.store import CAPACITY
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
    taken.append(_audited(desk, own, {sprint: "sprint", following: "following", board: "board"}))
    for target in (sprint, following):
        _act_spans_the_capacity(desk, target)
    return taken


def _audited(desk: Desk, own: list[str], named: dict[str, str]) -> list[str]:
    """The audit rows the reader lists of the organization - the reader's own actions and the rows of the workgroups
    the reader reads (`agent_hub.audit.query`) - as sorted texts: a row of a task the reader cannot read would be one
    more (its actor was the reader before the hub took the rows of such tasks). The order of an act's rows is random
    (`agent_hub.workplan.store._audit_moves`), so the rows are compared as a set, each by its action, actor, task and
    detail with the reader's tasks and the sprints named, and without its place (`seq`) and time."""
    reader = desk.scene.writer
    names = {**{task: f"own{index}" for index, task in enumerate(own)}, **named, reader.id: "reader"}
    found: list[str] = []
    page = ok(reader.browser.get(f"/v1/orgs/{desk.org}/audit", params={"limit": "200"}))
    while True:
        for row in page["rows"]:
            if not row["action"].startswith(("task.", "sprint.")):
                continue  # the scene's setup (invites, keys, workgroups) and the reader's reads, alike in every case
            shown = {key: row.get(key) for key in ("action", "actor_kind", "actor_id", "task_id", "detail")}
            found.append(json.dumps(shown, sort_keys=True))
        if page["next_before"] is None:
            break
        page = ok(
            reader.browser.get(f"/v1/orgs/{desk.org}/audit", params={"limit": "200", "before": page["next_before"]})
        )
    return sorted(UUID_RE.sub(lambda match: names.get(match.group(0), "other"), text) for text in found)


def _act_spans_the_capacity(desk: Desk, sprint: str) -> None:
    """The act on `sprint` (its completion, its archive) wrote exactly `CAPACITY` rows right before its own row: its
    rows `task.fields` and the rows `sprint.pad` that fill them up, whatever the number of tasks it moved - so the
    places of the rows a reader sees tell nothing of the tasks the reader cannot read (ADR-906 section 12,
    invariant 2)."""
    [(own,)] = desk.rows(
        "SELECT seq FROM hub.audit WHERE action IN ('sprint.complete', 'sprint.archive') AND target_id = %s", sprint
    )
    before = desk.rows(
        "SELECT action, detail ->> 'cause' FROM hub.audit WHERE seq >= %s AND seq < %s ORDER BY seq",
        int(own) - CAPACITY - 1,
        int(own),
    )
    causes = {"sprint_complete", "sprint_archived"}
    assert len(before) == CAPACITY + 1
    # the row before the act is none of its rows, and the act's `CAPACITY` rows are its moves and its fill
    assert before[0][0] != "sprint.pad", before[0]
    assert not (before[0][0] == "task.fields" and before[0][1] in causes), before[0]
    assert all(row[0] == "sprint.pad" or (row[0] == "task.fields" and row[1] in causes) for row in before[1:]), before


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
