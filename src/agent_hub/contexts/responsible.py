"""The responsible task of a pull request, for many pull requests in one query (ADR-1035 section 6, ADR-608, ADR-650).

The hub cannot read which pull request a tag names (04-crypto.md section 4.11): a caller names each pull request by its
opaque link tags under the workgroup's epochs, `(epoch, tag)` as `hub.pr_link` and `hub.pr_involvement` key them.
`responsible_many(connection, wg_id, links)` takes one list of such tags per pull request and answers, in the same
order, the task responsible for it, or None when no task is:

1. the task that created it (`via` `link_task`): the task of its `hub.pr_link` row (the newest one among its tags),
   while that task is not `closed`;
2. else the newest task that is not `closed` and pushed to it (`via` `last_pusher`): the task of its newest
   `hub.pr_involvement` row with the role `pushed` or `rebased` (by the row's time, then its ID);
3. else the link's task of point 1 although it is `closed` (`via` `link_task`, `living` false);
4. else None: no link, and no open task pushed to it.

Each answer is `{id, number, state, living, last_activity_at, via}`: the task's ID, number (null without one) and
state (`scheduling`, `starting`, `working`, `idle`, `failed`, `closed`), `living` - the task is not closed and its
newest main session has not ended (`sessions.derive.ENDING`) -, `last_activity_at` (`hub.task.last_activity_at`, the
answer's time format) and `via`.
Only rows of `wg_id` are read.
The whole rule is one SQL query through the primary key of `pr_link` and the index `pr_involvement_pull`, whatever the
number of pull requests; a caller with no tags gets one None per pull request without a query.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.sessions.derive import ENDING

Connection = psycopg.Connection[Any]
LINK_TASK, LAST_PUSHER = "link_task", "last_pusher"
PUSHING = ("pushed", "rebased")
"""The involvement roles that make a task the last pusher of a pull request (`pr_involvement.role`)."""

RESPONSIBLE = (
    "WITH wanted AS (SELECT w.item, w.epoch, w.tag FROM unnest(%(items)s::int[], %(epochs)s::int[], %(tags)s::text[])"
    " AS w(item, epoch, tag)),"
    " link AS (SELECT DISTINCT ON (w.item) w.item, l.task_id FROM wanted w JOIN hub.pr_link l"
    " ON l.wg_id = %(wg)s AND l.epoch = w.epoch AND l.tag = w.tag ORDER BY w.item, l.created_at DESC, l.epoch DESC),"
    " pusher AS (SELECT DISTINCT ON (w.item) w.item, i.task_id FROM wanted w JOIN hub.pr_involvement i"
    " ON i.wg_id = %(wg)s AND i.epoch = w.epoch AND i.tag = w.tag JOIN hub.task p ON p.id = i.task_id"
    " WHERE i.role = ANY(%(pushing)s::text[]) AND p.state <> 'closed' ORDER BY w.item, i.at DESC, i.id DESC),"
    # the link's task while it is open or nobody open pushed; else the newest open pusher
    " chosen AS (SELECT k.item, CASE WHEN lt.state <> 'closed' OR pusher.task_id IS NULL THEN link.task_id"
    " ELSE pusher.task_id END AS task_id, CASE WHEN lt.state <> 'closed' OR pusher.task_id IS NULL"
    f" THEN '{LINK_TASK}' ELSE '{LAST_PUSHER}' END AS via FROM (SELECT DISTINCT item FROM wanted) k"
    " LEFT JOIN link ON link.item = k.item LEFT JOIN hub.task lt ON lt.id = link.task_id"
    " LEFT JOIN pusher ON pusher.item = k.item)"
    " SELECT c.item, c.via, t.id, t.number, t.state, t.last_activity_at, t.state <> 'closed' AND COALESCE(("
    "SELECT s.state FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC"
    " LIMIT 1) <> ALL(%(ending)s::text[]), false) FROM chosen c JOIN hub.task t ON t.id = c.task_id"
)


def responsible_many(
    connection: Connection, wg_id: UUID | str, links: Sequence[Sequence[tuple[int, str]]]
) -> list[dict[str, Any] | None]:
    """The responsible task of each pull request (module docstring): `links[i]` are the `(epoch, tag)` pairs of pull
    request `i` in workgroup `wg_id`; the answer's entry `i` is its task or None."""
    items: list[int] = []
    epochs: list[int] = []
    tags: list[str] = []
    for index, pairs in enumerate(links):
        for epoch, tag in pairs:
            items.append(index)
            epochs.append(int(epoch))
            tags.append(str(tag))
    found: list[dict[str, Any] | None] = [None] * len(links)
    if not items:
        return found
    rows = connection.execute(
        RESPONSIBLE,
        {
            "items": items,
            "epochs": epochs,
            "tags": tags,
            "wg": wg_id,
            "pushing": list(PUSHING),
            "ending": sorted(ENDING),
        },
    ).fetchall()
    for item, via, task_id, number, state, active, living in rows:
        found[int(item)] = {
            "id": str(task_id),
            "number": None if number is None else int(number),
            "state": str(state),
            "living": bool(living),
            "last_activity_at": format_time(active),
            "via": str(via),
        }
    return found
