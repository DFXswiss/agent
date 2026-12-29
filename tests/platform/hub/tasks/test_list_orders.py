"""U-HUB-tasks (ADR-1191, #4177): the orders of a workgroup's task list over many tasks. Every page of every order and
filter names the tasks the rows of the tables say, in their order, and a page by activity or by urgency is read from
the index that holds its order, not sorted out of every task of the workgroup. No test here judges a time (ADR-3753);
`test_query_cost_timing.py` measures the list."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.attention.derive import OVERVIEW
from agent_hub.sessions import rows
from agent_hub.tasks import read
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.tasks import query_cost_scene as large
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.tasks.test_query_cost import worst  # noqa: F401 - the fixture of test_query_cost.py

Ticket = read.TicketFilter
Row = dict[str, Any]
READ = (
    "SELECT t.id, t.number, t.urgency, t.created_at, t.last_activity_at, t.closed_at, t.owner_id, t.assignee_id,"
    " a.category, a.reason FROM hub.task t LEFT JOIN hub.task_attention a ON a.task_id = t.id WHERE t.wg_id = %s"
)
NAMES = ("id", "number", "urgency", "created", "updated", "closed", "owner", "assignee", "category", "reason")
PERSON = UUID(large.person_id(3))
PAGE = 200
PAGES = 4
"""The pages read of each list: the first ones, across several cursors."""


def _waiting(row: Row) -> bool:
    return row["category"] in OVERVIEW["waiting"] and (row["category"], row["reason"]) != ("done", "closed")


FILTERS: dict[str, tuple[Ticket, Callable[[Row], bool]]] = {
    "all": (Ticket(), lambda _row: True),
    "low": (Ticket(urgency="low"), lambda row: row["urgency"] == "low"),
    "merge": (Ticket(situation="merge"), lambda row: row["reason"] == "merge"),
    "merge and high": (
        Ticket(situation="merge", urgency="high"),
        lambda row: row["reason"] == "merge" and row["urgency"] == "high",
    ),
    "waiting": (Ticket(overview="waiting"), _waiting),
    "done": (Ticket(work_state="done"), lambda row: (row["category"], row["reason"]) == ("done", "closed")),
    "mine": (Ticket(mine=PERSON), lambda row: PERSON in (row["owner"], row["assignee"])),
}


def _newest(at: datetime) -> float:
    return -at.timestamp()


ORDERS: dict[str, tuple[dict[str, Any], Callable[[Row], tuple[Any, ...]]]] = {
    "created": ({"order": "created"}, lambda row: (_newest(row["created"]),)),
    "activity": ({"order": "activity"}, lambda row: (_newest(row["updated"]),)),
    "urgency": ({"order": "urgency"}, lambda row: (-read.URGENCY_RANKS[row["urgency"]], _newest(row["updated"]))),
    "number": ({"sort": (("number", False),)}, lambda row: (row["number"],)),
    "priority, closed": (
        {"sort": (("priority", True), ("closed", False))},
        lambda row: (
            -read.URGENCY_RANKS[row["urgency"]],
            row["closed"] is None,
            0.0 if row["closed"] is None else row["closed"].timestamp(),
        ),
    ),
}


def test_every_page_of_every_order_names_the_tasks_of_the_tables(worst: tuple[Desk, large.Large]) -> None:  # noqa: F811
    desk, _scene = worst
    every = [dict(zip(NAMES, row, strict=True)) for row in desk.rows(READ, desk.wg)]
    with desk.hub.pool.connection() as connection:
        for order, (asked, key) in ORDERS.items():
            for name, (ticket, keeps) in FILTERS.items():
                # the task ID, descending, ends every order: sorted by it first, the stable sort keeps it
                found = sorted((row for row in every if keeps(row)), key=lambda row: row["id"].int, reverse=True)
                expected = [str(row["id"]) for row in sorted(found, key=key)]
                assert expected, name
                listed: list[str] = []
                before = None
                for _page in range(PAGES):
                    body = read.list_tasks(
                        connection, UUID(desk.wg), state=None, before=before, limit=PAGE, ticket=ticket, **asked
                    )
                    listed += [row["task_id"] for row in body["tasks"]]
                    before = body["next_before"]
                    if before is None:
                        break
                assert listed == expected[: PAGE * PAGES], (order, name)
                assert (before is None) == (len(expected) <= PAGE * PAGES), (order, name)


class _Explained:
    """A connection that answers the plan of a statement in place of its rows."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection

    def execute(self, statement: str, params: Any) -> Any:
        return self.connection.execute(f"EXPLAIN {statement}", params)


@pytest.mark.parametrize(
    ("order", "index"),
    [
        ((("t.last_activity_at", True),), "task_wg_activity"),
        (((read.RANK_SQL, True), ("t.last_activity_at", True)), "task_wg_urgency"),
    ],
)
def test_a_page_is_read_from_the_index_of_its_order(
    worst: tuple[Desk, large.Large],  # noqa: F811
    migrated_db: HubDatabase,
    order: tuple[tuple[str, bool], ...],
    index: str,
) -> None:
    desk, _scene = worst
    with migrated_db.admin() as admin:
        plan = [
            cast(str, line)
            for (line,) in rows.task_rows(cast(Any, _Explained(admin)), "t.wg_id = %s", [desk.wg, 51], order)
        ]
    text = "\n".join(plan)
    walked = next(place for place, line in enumerate(plan) if f"using {index} on task" in line)
    found = next(place for place, line in enumerate(plan) if "CTE page" in line)
    # between the page and its index stands the limit alone: nothing sorts the tasks of the workgroup
    assert not any("Sort" in line for line in plan[found:walked]), text
