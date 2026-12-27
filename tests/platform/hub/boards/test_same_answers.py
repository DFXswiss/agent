"""U-HUB-boards (ADR-906 section 3; E-87): the board's statements read the status a task stands in through the map of
the organization's statuses (`view.STATUS_KEY`, `view.MAP_CTE`, `view.CARD_STATUSES`) and the epic of a card from its
parent (`view.LANE_SQL`, `view.LANE_JOIN`) instead of calling `hub.board_status_key` and `hub.task_level` for every
task. On a seeded board - own statuses of a workflow, one of them archived with a successor, default statuses, a column
no task stands in, every swimlane, an epic of an own type, tasks in a workgroup the reader cannot read, a query - the
view, every page of every column's cards and every page of the lanes answer value for value what the statements of
before answered
(`_before_cards`, `_before_view_figures`: the statements of develop 1ae552d, six for the view, with the sprint of a
Scrum board and the estimate per column that WM-07 added to them, `agent_hub.workplan.store.UNIT_SQL`), for a reader and
for an admin, with and without a lane. The view's figures come from one read of the topic now (`view._view_figures`),
which counts the tasks per status before it places them, as the lanes (`view._lanes`) do; a column's count and page
(`view._column_total`, `view._column_page`) read each of its statuses on its own."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any
from uuid import UUID

import pytest

from agent_hub.boards import view
from agent_hub.workplan.store import UNIT_SQL
from tests.platform.hub.boards.support import (
    Flow,
    assign,
    board_of,
    column,
    fields,
    in_topic,
    ok,
    second_wg,
    status,
    task_of,
    topic,
)
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import move
from tests.platform.hub.workitems.support import own_type

Json = dict[str, Any]

BEFORE_LANES = {
    "assignee": "t.assignee_id::text",
    "urgency": "t.urgency",
    "epic": "(SELECT CASE WHEN hub.task_level(p.issue_type, p.type_id) = 'epic' THEN p.id ELSE p.parent_id END"
    " FROM hub.task p WHERE p.id = t.parent_id)::text",
}


def _before_cards(
    board: dict[str, Any], org: UUID, readable: Sequence[UUID], asked: view.Asked
) -> tuple[str, list[Any]]:
    """The statement of the cards as develop 1ae552d wrote it (`hub.board_status_key` and `hub.task_level` per task)."""
    del org
    columns, keys = view._keys(board)
    lane = BEFORE_LANES.get(board["swimlane"], "NULL::text")
    clauses = ["t.topic_id = %s", "t.wg_id = ANY(%s::uuid[])", *asked.where[0]]
    params: list[Any] = [columns, keys, board["topic_id"], list(readable), *asked.where[1]]
    if asked.lane == view.NO_VALUE:
        clauses.append(f"{lane} IS NULL")
    elif asked.lane is not None:
        clauses.append(f"{lane} = %s")
        params.append(asked.lane)
    if asked.scrum:
        clauses.append("t.sprint_id = %s")
        params.append(asked.sprint)
    sql = (
        f"SELECT t.id, t.rank, k.column_id, {lane} AS lane, t.status AS category, t.points, t.remaining_seconds,"
        " t.estimate_seconds FROM hub.task t"
        " JOIN unnest(%s::text[], %s::text[]) AS k(column_id, key)"
        " ON k.key = hub.board_status_key(t.topic_id, t.status_id, t.status)"
        f" WHERE {' AND '.join(clauses)}"
    )
    return sql, params


def _before_view_figures(
    connection: Any, board: dict[str, Any], org: UUID, readable: Sequence[UUID], asked: view.Asked
) -> view.ViewFigures:
    """The figures of the view as develop 1ae552d read them: six statements over `_before_cards` and `_before_wip`."""
    cards, params = _before_cards(board, org, readable, asked)
    counts = dict(connection.execute(f"SELECT column_id, count(*) FROM ({cards}) c GROUP BY column_id", params))
    first = connection.execute(
        f"SELECT column_id, id FROM (SELECT column_id, id, rank, row_number() OVER"
        f" (PARTITION BY column_id ORDER BY rank) AS place FROM ({cards}) c) f WHERE place <= %s"
        " ORDER BY column_id, rank",
        (*params, view.CARDS),
    ).fetchall()
    categories = dict(connection.execute(f"SELECT category, count(*) FROM ({cards}) c GROUP BY category", params))
    lanes, total = _before_lanes(connection, board, org, readable, asked, after=None, limit=view.LANES)
    wip = _before_wip(connection, board, asked)
    estimates = dict(
        connection.execute(
            f"SELECT column_id, {UNIT_SQL[board['estimate_unit']]} FROM ({cards}) t GROUP BY column_id", params
        )
    )
    shown = [(str(column), str(task)) for column, task in first]
    return counts, shown, categories, lanes, total, wip, {str(key): int(value) for key, value in estimates.items()}


def _before_total(
    connection: Any, board: dict[str, Any], org: UUID, readable: Sequence[UUID], asked: view.Asked, *, column: str
) -> int:
    cards, params = _before_cards(board, org, readable, asked)
    found = connection.execute(f"SELECT count(*) FROM ({cards}) c WHERE column_id = %s", (*params, column)).fetchone()
    return int(found[0])


def _before_page(
    connection: Any,
    board: dict[str, Any],
    org: UUID,
    readable: Sequence[UUID],
    asked: view.Asked,
    *,
    column: str,
    after: str | None,
    limit: int,
) -> list[Any]:
    """A page of a column's cards as develop 1ae552d read it."""
    cards, params = _before_cards(board, org, readable, asked)
    page = "" if after is None else " AND rank > %s"
    found: list[Any] = connection.execute(
        f"SELECT id, rank FROM ({cards}) c WHERE column_id = %s{page} ORDER BY rank LIMIT %s",
        (*params, column, *(() if after is None else (after,)), limit),
    ).fetchall()
    return found


def _before_lanes(
    connection: Any,
    board: dict[str, Any],
    org: UUID,
    readable: Sequence[UUID],
    asked: view.Asked,
    *,
    after: tuple[int, int, str] | None,
    limit: int,
) -> tuple[list[dict[str, Any]], int]:
    """A page of the lanes as develop 1ae552d read it: the number of all lanes and the page in two statements."""
    if board["swimlane"] == "none":
        return [], 0
    cards, params = _before_cards(board, org, readable, asked)
    grouped = f"SELECT lane, count(*) AS n FROM ({cards}) c GROUP BY lane"
    total = connection.execute(f"SELECT count(*) FROM ({grouped}) g", params).fetchone()[0]
    page = "" if after is None else " WHERE ((lane IS NULL)::int, -n, COALESCE(lane, '')) > (%s, %s, %s)"
    found = connection.execute(
        f"SELECT lane, n FROM ({grouped}) g{page} ORDER BY (lane IS NULL), n DESC, lane LIMIT %s",
        (*params, *(after or ()), limit),
    ).fetchall()
    return [{"key": view.NO_VALUE if lane is None else lane, "count": count} for lane, count in found], total


def _before_wip(connection: Any, board: dict[str, Any], asked: view.Asked) -> dict[str, int]:
    columns, keys = view._keys(board)
    sprint = " AND t.sprint_id = %s" if asked.scrum else ""
    found = connection.execute(
        "SELECT k.column_id, count(*) FROM hub.task t JOIN unnest(%s::text[], %s::text[]) AS k(column_id, key)"
        f" ON k.key = hub.board_status_key(t.topic_id, t.status_id, t.status) WHERE t.topic_id = %s{sprint}"
        " GROUP BY k.column_id",
        (columns, keys, board["topic_id"], *((asked.sprint,) if asked.scrum else ())),
    ).fetchall()
    return {str(found_column): int(count) for found_column, count in found}


def _pages(actor: Actor, path: str, **params: Any) -> list[Json]:
    pages: list[Json] = []
    cursor: str | None = None
    for _ in range(100):
        page = ok(actor.browser.get(path, params={**params, **({"cursor": cursor} if cursor else {})}))
        pages.append(page)
        cursor = page["next_cursor"]
        if cursor is None:
            return pages
    raise AssertionError(path)


QUERY = json.dumps({"where": {"field": "priority", "op": "=", "value": "high"}})
"""A query of the hub part that filters every figure but the WIP count."""


def _everything(desk: Desk, actor: Actor, boards: Sequence[str], lanes: Sequence[str | None]) -> Json:
    """The view, every page of every live column's cards (two a page) and every page of the lanes (one a page) of
    each board, without a lane, with each of `lanes` and under `QUERY`."""
    found: Json = {}
    for board in boards:
        base = f"/v1/orgs/{desk.org}/boards/{board}"
        for lane in (None, *lanes, "query"):
            asked = {} if lane is None else {"query": QUERY} if lane == "query" else {"lane": lane}
            shown = actor.browser.get(f"{base}/view", params=asked or None)
            if shown.status_code == 400:  # a lane of another kind than the board's swimlane
                found[f"{board}/{lane}"] = shown.json()
                continue
            answer = ok(shown)
            found[f"{board}/{lane}/view"] = answer
            for entry in answer["columns"]:
                found[f"{board}/{lane}/{entry['column_id']}"] = _pages(
                    actor, f"{base}/columns/{entry['column_id']}/cards", limit="2", **asked
                )
        found[f"{board}/lanes/query"] = _pages(actor, f"{base}/lanes", limit="1", query=QUERY)
        lane_pages = _pages(actor, f"{base}/lanes", limit="1")
        found[f"{board}/lanes"] = lane_pages
        last = lane_pages[-1]["lanes"]
        if last:  # a page after the last lane: none, and the number of all lanes
            key = last[-1]["key"]
            after = view.encode_cursor(
                {"e": int(key == view.NO_VALUE), "n": last[-1]["count"], "k": "" if key == view.NO_VALUE else key}
            )
            found[f"{board}/lanes/after"] = ok(actor.browser.get(f"{base}/lanes", params={"cursor": after}))
    return found


def test_the_board_answers_what_it_answered_before(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = desk.scene
    subject = topic(desk)
    kept, gone, waiting, spare = new_id(), new_id(), new_id(), new_id()
    flow = Flow(
        desk,
        statuses=[
            status(kept, "inProgress"),
            status(gone, "inProgress"),
            status(waiting, "todo"),
            status(spare, "todo"),
        ],
    )
    flow.transitions = [move(new_id(), None, found) for found in (kept, gone, waiting, spare)]
    flow = flow.saved()
    hidden = second_wg(desk, scene.writer)
    epic = task_of(desk, "epic")
    theme = task_of(desk, "custom", type_id=own_type(desk, "epic"))
    shown = in_topic(desk, subject, 9)
    unseen = in_topic(desk, subject, 4, wg=hidden)
    hidden_epic = task_of(desk, "epic", wg=hidden)
    # the default statuses first, while the topic has no workflow of its own; then the workflow and its statuses
    for task, body in (
        (shown[4], {"status": "completed"}),
        (shown[5], {"status": "inProgress", "parent_id": epic, "issue_type": "story"}),
        (unseen[2], {"status": "completed"}),
    ):
        response = fields(desk, task, body)
        assert response.status_code == 200, response.text
    assert assign(desk, subject, flow.id).status_code == 200
    for task, body in (
        (shown[0], {"status_id": kept, "parent_id": epic, "issue_type": "story", "urgency": "high"}),
        (shown[1], {"status_id": gone, "parent_id": theme, "issue_type": "story", "assignee_id": scene.writer.id}),
        (shown[2], {"status_id": waiting, "urgency": "low"}),
        (shown[3], {"status_id": kept, "assignee_id": scene.reader.id}),
        (unseen[0], {"status_id": kept, "parent_id": hidden_epic, "issue_type": "story"}),
        (unseen[1], {"status_id": gone, "urgency": "high"}),
    ):
        response = fields(desk, task, body)
        assert response.status_code == 200, response.text
    # `gone` is archived with the successor `kept`: its tasks wait for the job and stand in `kept` meanwhile
    read = flow.read()
    flow.version = read["version"]
    flow.statuses = [
        {
            "status_id": row["status_id"],
            "category": row["category"],
            "category_default": row["category_default"],
            **({"archived": True, "move_to": kept} if row["status_id"] == gone else {}),
        }
        for row in read["statuses"]
    ]
    flow.transitions = [
        {key: row[key] for key in ("transition_id", "from_status_id", "to_status_id", "conditions")}
        for row in read["transitions"]
    ]
    saved = flow.put()
    assert saved.status_code == 200, saved.text
    boards = [
        board_of(
            desk,
            subject,
            column(new_id(), "todo", waiting, wip_max=2),
            column(new_id(), kept, "inProgress"),
            column(new_id(), "completed"),
            column(new_id(), spare),  # a column no task stands in
            swimlane=swimlane,
        )[0]
        for swimlane in ("epic", "assignee", "urgency", "none")
    ]
    # a board whose live column shows no status: no task stands on it, and its view is empty as before
    empty = board_of(desk, subject, column(new_id()), swimlane="epic")[0]
    boards.append(empty)
    lanes = ("none", epic, theme, scene.writer.id, "high")

    def taken() -> Json:
        return {
            name: _everything(desk, actor, boards, lanes)
            for name, actor in (("reader", scene.reader), ("admin", scene.admin))
        }

    now = taken()
    with monkeypatch.context() as before:
        before.setattr(view, "_column_total", _before_total)
        before.setattr(view, "_column_page", _before_page)
        before.setattr(view, "_view_figures", _before_view_figures)
        before.setattr(view, "_lanes", _before_lanes)
        then = taken()
    assert now == then
    # the scene is what it claims: every kind of card is on the boards, and the reader's answers tell no unseen task
    epic_view = now["reader"][f"{boards[0]}/None/view"]
    assert {lane["key"] for lane in epic_view["lanes"]} >= {epic, theme, "none"}
    assert sum(entry["count"] for entry in epic_view["columns"]) == 9
    assert sum(entry["wip_count"] for entry in epic_view["columns"]) == 13
    assert all(task not in repr(now["reader"]) for task in unseen)
    assert sum(entry["count"] for entry in now["admin"][f"{boards[0]}/None/view"]["columns"]) == 13
    empty_view = now["admin"][f"{empty}/None/view"]
    assert [entry["count"] for entry in empty_view["columns"]] == [0]
    assert empty_view["lanes"] == []
    assert empty_view["lanes_total"] == 0
