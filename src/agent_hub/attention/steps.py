"""The open steps of a person: `GET /v1/me/open-steps` (ADR-2911, 03-api.md section 4.6).

A session asks no question. What only a person can do it records with `person.request` as a task that waits for that
person; its attention record is `needs_decision/assigned` with the person as its reference until the task is closed
(`agent_hub.attention.derive`, rule 6). This list holds every such record that waits for the caller - also a task a
colleague assigned to them -, across all their organizations, in the workgroups they read now: the most urgent first
(`RANKS`), within an urgency the longest waiting first. It is a view of `hub.task_attention` and stores nothing.

The page's keys are chosen first, from the caller's range of the index `task_attention_step` and the urgency of its
tasks, and only the chosen tasks are read in full (ADR-1191). The cursor `next_before` names the urgency, the time and
the task of the page's last row, so a page continues in the list order.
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
_PAGE = (
    f"SELECT {ROW_COLUMNS}, {rows.TASK_COLUMNS} FROM hub.task_attention a JOIN hub.task t ON t.id = a.task_id"
    " WHERE a.task_id = ANY(%b::uuid[])"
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
    `GET /v1/orgs/{org}/attention`, and the cursor of the next page."""
    query, params = _KEYS, {"user": user, "limit": limit + 1}
    if before is not None:
        rank, since, task = decode_cursor(before)
        query += f" AND ({_RANK}, a.since, a.task_id) > (%(rank)s, %(since)s, %(task)s)"
        params |= {"rank": rank, "since": since, "task": task}
    keys: list[Key] = [
        (int(row[0]), row[1], row[2])
        for row in connection.execute(query + " ORDER BY 1, 2, 3 LIMIT %(limit)s", params).fetchall()
    ]
    page = keys[:limit]
    found = connection.execute(_PAGE, ([key[2] for key in page],)).fetchall() if page else []
    items = {
        row[0]: {"task": rows.task_row_json(row[ROW_WIDTH:]), "attention": attention_json(row[:ROW_WIDTH])}
        for row in found
    }
    return {
        "items": [items[key[2]] for key in page if key[2] in items],
        "next_before": encode_cursor(page[-1]) if len(keys) > limit else None,
    }
