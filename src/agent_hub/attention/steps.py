"""The tasks that wait for a person by name: `GET /v1/me/open-steps` (ADR-2911, 03-api.md section 4.6).

A person assigns a task to another, and a session recorded one with `person.request` until the hub refused that
(ADR-2911 as amended by #3282); no session adds one any more. Its attention record is `needs_decision/assigned` with
the person as its reference (`agent_hub.attention.derive`): a task a person assigned until it is started or closed, a
step a session recorded until it is closed (rule 1a). This list holds every such
record that waits for the caller, across all their organizations, in the workgroups they read now: the most urgent first
(`RANKS`), within an urgency the longest waiting first. It is a view of `hub.task_attention` and stores nothing.

The page is one statement, so its rights and its rows are of one state of the database: no row is read after the right
to it ended. It reads the caller's keys first, from their range of the index `task_attention_step` and the urgency of
its tasks, counts them (`total`), and reads only the tasks of the page in full (ADR-1191). The cursor `next_before`
names the urgency, the time and the task of the page's last row, so a page continues in the list order.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.attention.derive import ASSIGNED
from agent_hub.attention.store import ROW_COLUMNS, ROW_WIDTH, attention_json
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.tasks import CURSOR_MAX, EPOCH
from agent_hub.errors import HubError
from agent_hub.sessions import rows

Connection = psycopg.Connection[Any]
RANKS: tuple[str, ...] = ("urgent", "high", "normal", "low")
"""The urgencies in the order of the list."""
Key = tuple[int, datetime, UUID]
"""The place of a row in the list: the position of its urgency, the time it waits since, its task."""
KEY_WIDTH = 3
"""The columns of a `Key`, the first ones of a page's row."""

_RANK = "array_position(ARRAY[" + ", ".join(f"'{name}'" for name in RANKS) + "]::text[], t.urgency::text)"
_READABLE = (
    "SELECT x.wg_id FROM hub.wg_access x JOIN hub.wg w ON w.id = x.wg_id"
    " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = x.user_id AND m.removed_seq IS NULL"
    " WHERE x.user_id = %(user)s AND x.revoked_seq IS NULL"
)
"""The workgroups of every organization the caller reads (the rule of `agent_hub.attention.read.READABLE`)."""
_KEYS = (
    f"SELECT {_RANK} AS rank, a.since, a.task_id FROM hub.task_attention a JOIN hub.task t ON t.id = a.task_id"
    f" WHERE a.ref_id = %(user)s AND a.reason = '{ASSIGNED[1]}' AND a.wg_id IN ({_READABLE})"
)
_AFTER = " WHERE (rank, since, task_id) > (%(rank)s, %(since)s, %(task)s)"
"""The keys behind the cursor."""


def page_query(*, after: bool) -> str:
    """The statement of a page (module docstring): one key more than the page tells whether another page follows. Its
    last column is the number of all steps; a page without a row answers it alone, with null keys."""
    return (
        f"WITH step AS MATERIALIZED ({_KEYS}), page AS MATERIALIZED"
        f" (SELECT rank, since, task_id FROM step{_AFTER if after else ''} ORDER BY 1, 2, 3 LIMIT %(limit)s)"
        f" SELECT page.rank, page.since, page.task_id, {ROW_COLUMNS}, {rows.TASK_COLUMNS}, counted.total"
        " FROM (SELECT count(*) AS total FROM step) counted LEFT JOIN page ON true"
        " LEFT JOIN hub.task_attention a ON a.task_id = page.task_id LEFT JOIN hub.task t ON t.id = page.task_id"
        " ORDER BY 1, 2, 3"
    )


def encode_cursor(key: Key) -> str:
    """The opaque cursor of a row of the list."""
    rank, since, task = key
    micros = (since - EPOCH) // timedelta(microseconds=1)
    return b64u_encode(canonical({"at": micros, "id": str(task), "rank": rank}))


def decode_cursor(text: str) -> Key:
    """The key of a cursor of this list; anything else is `400 request_invalid` at `/before`."""
    try:
        if len(text) > CURSOR_MAX:
            raise ValueError("not a cursor")
        data = json.loads(b64u_decode(text))
        key = int(data["rank"]), EPOCH + timedelta(microseconds=int(data["at"])), UUID(data["id"])
        if not 1 <= key[0] <= len(RANKS) or encode_cursor(key) != text:
            raise ValueError("not a cursor")
    except (CryptoError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None
    return key


def list_steps(connection: Connection, user: UUID, *, before: str | None, limit: int) -> dict[str, Any]:
    """One page of the caller's open steps (module docstring), each `{task, attention}` like the rows of
    `GET /v1/orgs/{org}/attention`, the cursor of the next page and the number of all steps, whatever the page."""
    params: dict[str, Any] = {"user": user, "limit": limit + 1}
    if before is not None:
        rank, since, task = decode_cursor(before)
        params |= {"rank": rank, "since": since, "task": task}
    answered = connection.execute(page_query(after=before is not None), params).fetchall()
    found = [row for row in answered if row[0] is not None]
    page = found[:limit]
    last = KEY_WIDTH + ROW_WIDTH
    return {
        "items": [
            {"task": rows.task_row_json(row[last:-1]), "attention": attention_json(row[KEY_WIDTH:last])} for row in page
        ],
        "next_before": encode_cursor((int(page[-1][0]), page[-1][1], page[-1][2])) if len(found) > limit else None,
        "total": int(answered[0][-1]),
    }
