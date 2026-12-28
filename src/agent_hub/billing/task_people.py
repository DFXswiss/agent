"""The people of the charges of a task, page by page (`GET /v1/tasks/{task}/charges/people`,
contracts/changes/LISTS-HUB-PARTS.md): the rows of `people` of `GET /v1/tasks/{task}/charges`, the largest amount first,
then by the ID of the person; the unattributed consumption (`user_id` null) is last whatever its amount.

The cursor names the place of the last row. The amounts are those of the request, so a person whose amount rises above
the cursor between two pages is missing until the list is read again. The rows and `total` come from one statement; a
task has few people, so every row is read and the page is cut from them.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.billing.listing import CHARGE_SUMS, person, sums
from agent_hub.events import paging
from agent_hub.events.totals import TOTAL_MAX

Connection = psycopg.Connection[Any]
_KEY = re.compile(r"([0-9]{1,18}):([0-9a-f-]{36})?")

Place = tuple[bool, int, str]
"""The place of a row in the order: without a person, the amount negated, the person."""


def _place(row: dict[str, Any]) -> Place:
    return row["user_id"] is None, -row["total_micro_usd"], row["user_id"] or ""


def person_key(text: str) -> Place:
    """The key of a cursor: `<amount>:<person>`, without a person for the unattributed consumption."""
    found = _KEY.fullmatch(text)
    if found is None:
        raise ValueError("not a person")
    user = found[2] or ""
    if user and str(UUID(user)) != user:
        raise ValueError("not a person")
    return not user, -int(found[1]), user


def ordered(rows: Sequence[Sequence[Any]]) -> list[dict[str, Any]]:
    """The `charge_person` entries of `(user, *sums)` rows in the order of the pages (module docstring)."""
    return sorted(({"user_id": person(row[0]), **sums(tuple(row[1:]))} for row in rows), key=_place)


def page(connection: Connection, task: UUID, window: paging.Window) -> dict[str, Any]:
    """One page of the people of the charges of the task (module docstring)."""
    rows = ordered(
        connection.execute(
            f"SELECT triggered_by, {CHARGE_SUMS} FROM hub.charge WHERE task_id = %s GROUP BY triggered_by", (task,)
        ).fetchall()
    )
    behind = rows if window.before is None else [row for row in rows if _place(row) > window.before[1]]
    listed, more = paging.cut(behind, window.limit)
    after = None
    if more:
        last = listed[-1]
        after = paging.encode_cursor(paging.EPOCH, f"{last['total_micro_usd']}:{last['user_id'] or ''}")
    return {"people": listed, "next_before": after, "total": min(len(rows), TOTAL_MAX + 1)}
