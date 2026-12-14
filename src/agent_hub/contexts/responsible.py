"""The responsible task of a pull request, for many pull requests in one query (ADR-1035 section 6, ADR-608, ADR-650).

The hub cannot read which pull request a tag names (04-crypto.md section 4.11): a caller names each pull request by its
opaque link tags under the workgroup's epochs, `(epoch, tag)` as `hub.pr_link` and `hub.pr_involvement` key them.
`responsible_many(connection, wg_id, links)` takes one list of such tags per pull request and answers, in the same
order, the task responsible for it, or None when no task is.
The rule is the conflict watch's (ADR-608 amendment point 1, `agent_hub.contexts.watch`), imported and not copied, so
the overview, the conflict watch and `watching_task_id` of the link routes always name the same task:

1. a pull request with a link (`hub.pr_link`, the newest one among its tags) is answered with the task the watch watches
   that link for (`watch.WATCHER`, `watch.WATCHING_TASK`):
   - the task of its link while that task is not `closed` (`via` `link_task`);
   - else the open task with the newest `hub.pr_involvement` row of the link in a working role (`watch.WORKING_ROLES`:
     created, adopted, pushed, rebased, resolved its conflicts, asked) while the link has no outcome and no pending
     auto-merge outcome (`via` `last_worker`);
   - else the closed task of its link (`via` `link_task`, `living` false);
2. a pull request without a link (no task created or adopted it) is answered with the open task with its newest
   `hub.pr_involvement` row in a working role (`via` `last_worker`);
3. else None.

Each answer is `{id, number, state, living, last_activity_at, via}`: the task's ID, number and state (`scheduling`,
`starting`, `working`, `idle`, `failed`, `closed`), `living` - the task is not closed and its newest main session has
not ended (`sessions.derive.ENDING`) -, `last_activity_at` (`hub.task.last_activity_at`, the answer's time format) and
`via`.
Only rows of `wg_id` are read.
The whole rule is one SQL query through the primary key of `pr_link` and the index `pr_involvement_pull`, whatever the
number of pull requests; a caller with no tags gets one None per pull request without a query.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.contexts.watch import WATCHER, WATCHING_TASK, WORKING_ROLES
from agent_hub.crypto.encoding import format_time
from agent_hub.sessions.derive import ENDING

Connection = psycopg.Connection[Any]
LINK_TASK, LAST_WORKER = "link_task", "last_worker"

RESPONSIBLE = (
    "WITH wanted AS (SELECT w.item, w.epoch, w.tag FROM unnest(%(items)s::int[], %(epochs)s::int[], %(tags)s::text[])"
    " AS w(item, epoch, tag)),"
    # a linked pull request: the task the conflict watch watches its newest link for (its own, else the adopting one)
    f" link AS (SELECT DISTINCT ON (w.item) w.item, {WATCHING_TASK} AS task_id, i.task_id IS NOT NULL AS adopted"
    " FROM wanted w JOIN hub.pr_link l ON l.wg_id = %(wg)s AND l.epoch = w.epoch AND l.tag = w.tag"
    f" JOIN hub.task t ON t.id = l.task_id{WATCHER} ORDER BY w.item, l.created_at DESC, l.epoch DESC),"
    # a pull request without a link: the open task that took part in it last in a working role
    " worker AS (SELECT DISTINCT ON (w.item) w.item, i.task_id FROM wanted w JOIN hub.pr_involvement i"
    " ON i.wg_id = %(wg)s AND i.epoch = w.epoch AND i.tag = w.tag JOIN hub.task p ON p.id = i.task_id"
    " WHERE i.role = ANY(%(roles)s::text[]) AND p.state <> 'closed' ORDER BY w.item, i.at DESC, i.id DESC),"
    " chosen AS (SELECT k.item, COALESCE(link.task_id, worker.task_id) AS task_id,"
    f" CASE WHEN link.item IS NOT NULL AND NOT link.adopted THEN '{LINK_TASK}' ELSE '{LAST_WORKER}' END AS via"
    " FROM (SELECT DISTINCT item FROM wanted) k LEFT JOIN link ON link.item = k.item"
    " LEFT JOIN worker ON worker.item = k.item)"
    " SELECT c.item, c.via, t.id, t.number, t.state, t.last_activity_at, t.state <> 'closed' AND COALESCE(("
    "SELECT s.state FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC"
    " LIMIT 1) <> ALL(%(ending)s::text[]), false) FROM chosen c JOIN hub.task t ON t.id = c.task_id"
)
"""The rule of the module docstring in one query (the parameters of `responsible_many`)."""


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
            "roles": list(WORKING_ROLES),
            "ending": sorted(ENDING),
        },
    ).fetchall()
    for item, via, task_id, number, state, active, living in rows:
        found[int(item)] = {
            "id": str(task_id),
            "number": int(number),
            "state": str(state),
            "living": bool(living),
            "last_activity_at": format_time(active),
            "via": str(via),
        }
    return found
