"""U-HUB-boards (ADR-906 section 3; work packages WM-05 and WM-08): the page of the task list by rank reads the figures
of the links of its tasks once for the whole page (`agent_hub.sessions.rows.pr_links_join`) instead of three times per
row, and answers exactly the rows the list in the order of creation answers, which reads them per row: the number of a
task's links (`pr_links`), of those without an outcome (`pr_open`) and the "no PR" mark (`no_pr_at`, only while no link
is open or merged). The children of an epic - the task page's read - are such a page."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from agent_hub.sessions import rows
from tests.platform.hub.boards.support import capture, fields
from tests.platform.hub.operations.support import tag
from tests.platform.hub.tasks.support import Desk

Json = dict[str, Any]


def _link(desk: Desk, task: str, name: str, outcome: str | None = None) -> None:
    """A person's link of the task, with its outcome (None: open)."""
    at = None if outcome is None else desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at, outcome, outcome_at,"
        " outcome_seen_at) VALUES (%s, 1, %s, %s, %s, now(), %s, %s, %s)",
        desk.wg,
        tag(name),
        task,
        desk.scene.writer.id,
        outcome,
        at,
        at,
    )


def _changed(desk: Desk, session: str) -> None:
    """The session reported a first change an hour ago (the "no PR" mark, contracts/changes/DRAFT-PR.md)."""
    desk.execute(
        "UPDATE hub.session SET draft_missing_since = %s WHERE id = %s", desk.hub.clock() - timedelta(hours=1), session
    )


def _listed(desk: Desk, **params: Any) -> dict[str, Json]:
    response = desk.scene.writer.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params={"limit": 200, **params})
    assert response.status_code == 200, response.text
    return {row["task_id"]: row for row in response.json()["tasks"]}


def test_the_page_by_rank_answers_the_links_and_the_mark_as_the_list_by_creation(desk: Desk) -> None:
    plain, opened, merged, closed, mixed = (capture(desk) for _ in range(5))
    _link(desk, opened, "opened")
    _link(desk, merged, "merged", "merged")
    _link(desk, closed, "closed", "closed")
    for name, outcome in (("a", None), ("b", "merged"), ("c", "closed"), ("d", None)):
        _link(desk, mixed, f"mixed-{name}", outcome)
    # the mark: a task without a link, one with only a closed link (both marked), one with an open link (none)
    marked, session = desk.started()
    _changed(desk, session)
    marked_closed, session = desk.started()
    _changed(desk, session)
    _link(desk, marked_closed, "marked-closed", "closed")
    unmarked, session = desk.started()
    _changed(desk, session)
    _link(desk, unmarked, "unmarked-open")
    by_rank, by_creation = _listed(desk, order="rank"), _listed(desk)
    assert by_rank == by_creation
    figures = {task: (row["pr_links"], row["pr_open"], "no_pr_at" in row) for task, row in by_rank.items()}
    assert figures[plain] == (0, 0, False)
    assert figures[opened] == (1, 1, False)
    assert figures[merged] == (1, 0, False)
    assert figures[closed] == (1, 0, False)
    assert figures[mixed] == (4, 2, False)
    assert figures[marked] == (0, 0, True)
    assert figures[marked_closed] == (1, 0, True)
    assert figures[unmarked] == (1, 1, False)
    # the same figures as the task's own read, which counts the links by the task's ID (`rows.tasks_json`)
    for task, row in by_rank.items():
        own = desk.task(task)
        assert (own["pr_links"], own["pr_open"], own.get("no_pr_at")) == figures[task][:2] + (row.get("no_pr_at"),)


def test_the_children_by_rank_page_by_their_cursor_with_their_links(desk: Desk) -> None:
    epic = capture(desk)
    assert fields(desk, epic, {"issue_type": "epic"}).status_code == 200
    stories = [capture(desk) for _ in range(5)]
    for story in stories:
        assert fields(desk, story, {"issue_type": "story", "parent_id": epic}).status_code == 200
    _link(desk, stories[1], "story-1")
    _link(desk, stories[3], "story-3", "merged")
    # a task of the workgroup that is no child: never on the page, its links never counted
    other = capture(desk)
    _link(desk, other, "other")
    query = json.dumps({"where": {"field": "parent", "op": "=", "value": epic}})
    first = _listed_page(desk, query, None)
    assert [row["task_id"] for row in first["tasks"]] == stories[:3]
    rest = _listed_page(desk, query, first["next_before"])
    assert [row["task_id"] for row in rest["tasks"]] == stories[3:]
    assert rest["next_before"] is None
    found = {row["task_id"]: (row["pr_links"], row["pr_open"]) for row in first["tasks"] + rest["tasks"]}
    assert found == {stories[0]: (0, 0), stories[1]: (1, 1), stories[2]: (0, 0), stories[3]: (1, 0), stories[4]: (0, 0)}


def _listed_page(desk: Desk, query: str, before: str | None) -> Json:
    params: Json = {"query": query, "order": "rank", "limit": 3}
    if before is not None:
        params["before"] = before
    response = desk.scene.writer.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_the_columns_of_the_page_are_the_columns_of_a_row_but_for_the_links() -> None:
    # every other reader keeps the statement it had: one read of the links per row
    per_row, per_page = rows.task_columns(), rows.task_columns("pl")
    assert per_row == rows.TASK_COLUMNS
    assert per_row.count("hub.pr_link") == 3
    assert "hub.pr_link" not in per_page
    for figure in ("NOT coalesce(pl.live, false)", "coalesce(pl.total, 0)", "coalesce(pl.open, 0)"):
        assert figure in per_page
    join = rows.pr_links_join("page", "pl")
    assert join.startswith("LEFT JOIN (SELECT l.task_id,")
    assert join.endswith(") pl ON pl.task_id = t.id")
    assert "WHERE l.task_id IN (SELECT id FROM page) GROUP BY l.task_id" in join
