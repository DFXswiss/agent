"""Who made a pull request, across every workgroup the caller reads, in one read (ADR-930; 03-api.md section 4.6).

`GET /v1/me/pr-involvement?at=<wg>.<epoch>.<tag>` (`at` repeated, 1 to `PLACES_MAX`): the hub still cannot read which
pull request a tag names (04-crypto.md section 4.11), so the client computes the opaque tag of the pull request under
every workgroup epoch it holds and names them all in one request instead of one request per workgroup and epoch.

- `unread`: the named workgroups the caller does not read (`wg:read` as on the workgroup route, `rights.can`), sorted;
  their tags are not looked at, so a caller never learns whether a workgroup it does not read knows the pull request.
- `places`: every named tag of a readable workgroup that a link or an involvement row names - found in one query
  through the primary key of `pr_link` and the index `pr_involvement_pull`, never by a scan of the tasks - as
  `{wg_id, org_id, epoch, tag, answer}`, `answer` exactly as `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}`
  answers it (`involvement.read`). A tag nothing names is left out, so a pull request no platform task touched answers
  no place.
- `tasks`: every task those answers name, in the order of the places and their tasks, with what a person asks first:
  its `number`, `state`, `owner_id` and the person behind the owner (`person_id`: the owner itself, or the user of an
  agent of `hub.agent` when the owner is one, `owner_kind` `user` or `agent`), and `title`: its newest `task.meta`
  event exactly as stored (`events.read.stored_json`), or null; the client opens and verifies it, the hub never reads
  it. The person's name stays a sealed profile event of the organization the client reads itself. For the responsible
  person of a pull request (PR-LIST-OPEN) each task also carries `assignee_id` (the task's responsible user, null
  without one) and `opened`: its oldest `task.meta` events exactly as stored (at most `OPENED_MAX`, oldest first),
  whose first signed author that is a person or an agent account opened the task (the client decides it from the
  verified events and the organization's log).

The work is the right check of each named workgroup (one or two queries each, as on the workgroup route), one indexed
query for the named tags, one for the tasks and `involvement.read` per place found (normally one); no GitHub call.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from agent_hub.contexts import involvement
from agent_hub.events.read import stored_json
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
PLACES_MAX = 200
"""The tags one request names at most (`at`): every epoch of every workgroup a person reads, with room to spare."""
Place = tuple[UUID, int, str]
OPENED_MAX = 3
"""The oldest `task.meta` events of a task the answer carries (`opened`): the client takes the signed author of the
first one a person or an agent account wrote as the person who opened the task (a device may write a title
first)."""
_TASKS = (
    "SELECT t.id, t.org_id, t.wg_id, t.number, t.state, t.owner_id, a.user_id,"
    " e.scope_seq, e.received_at, e.header_text, e.ct, e.sig, t.assignee_id,"
    " o.seqs, o.received, o.headers, o.cts, o.sigs"
    " FROM hub.task t LEFT JOIN hub.agent a ON a.id = t.owner_id"
    " LEFT JOIN LATERAL (SELECT scope_seq, received_at, header_text, ct, sig FROM hub.event"
    " WHERE task_id = t.id AND scope_id = t.wg_id AND kind = 'task.meta' ORDER BY scope_seq DESC LIMIT 1) e ON true"
    # the oldest `OPENED_MAX` title events in the same query (one round trip, as before PR-LIST-OPEN), oldest first
    " LEFT JOIN LATERAL (SELECT array_agg(scope_seq ORDER BY scope_seq) AS seqs,"
    " array_agg(received_at ORDER BY scope_seq) AS received, array_agg(header_text ORDER BY scope_seq) AS headers,"
    " array_agg(ct ORDER BY scope_seq) AS cts, array_agg(sig ORDER BY scope_seq) AS sigs"
    " FROM (SELECT scope_seq, received_at, header_text, ct, sig FROM hub.event"
    " WHERE task_id = t.id AND scope_id = t.wg_id AND kind = 'task.meta' ORDER BY scope_seq LIMIT %s) f) o ON true"
    " WHERE t.id = ANY(%s)"
)


def _readable(connection: Connection, user: UUID, wgs: list[UUID]) -> dict[UUID, UUID]:
    """The organization of every workgroup of `wgs` the user reads."""
    found: dict[UUID, UUID] = {}
    for wg in wgs:
        org = rights.wg_org(connection, wg)
        if org is not None and rights.can(connection, user, rights.WG_READ, wg_id=wg):
            found[wg] = org
    return found


def _named(connection: Connection, places: list[Place]) -> set[Place]:
    """The places a link or an involvement row names (one query, by the keys of both tables)."""
    if not places:
        return set()
    rows = connection.execute(
        "SELECT p.wg_id, p.epoch, p.tag FROM unnest(%s::uuid[], %s::integer[], %s::text[]) AS p(wg_id, epoch, tag)"
        " WHERE EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.wg_id = p.wg_id AND l.epoch = p.epoch AND l.tag = p.tag)"
        " OR EXISTS (SELECT 1 FROM hub.pr_involvement i"
        " WHERE i.wg_id = p.wg_id AND i.epoch = p.epoch AND i.tag = p.tag)",
        ([place[0] for place in places], [place[1] for place in places], [place[2] for place in places]),
    ).fetchall()
    return {(row[0], int(row[1]), str(row[2])) for row in rows}


def _opened(row: tuple[Any, ...]) -> list[dict[str, Any]]:
    """The task's oldest title events of the row (`OPENED_MAX`, oldest first), each exactly as stored."""
    if row[13] is None:
        return []
    return [stored_json(event) for event in zip(row[13], row[14], row[15], row[16], row[17], strict=True)]


def _task(row: tuple[Any, ...]) -> dict[str, Any]:
    agent_user = row[6]
    return {
        "assignee_id": None if row[12] is None else str(row[12]),
        "opened": _opened(row),
        "task_id": str(row[0]),
        "org_id": str(row[1]),
        "wg_id": str(row[2]),
        "number": None if row[3] is None else int(row[3]),
        "state": row[4],
        "owner_id": str(row[5]),
        "owner_kind": "user" if agent_user is None else "agent",
        "person_id": str(row[5] if agent_user is None else agent_user),
        "title": None if row[7] is None else stored_json(row[7:12]),
    }


def lookup(
    connection: Connection,
    user: UUID,
    places: list[Place],
    *,
    now: Any,
    online_seconds: int,
    auto_fix: bool = False,
) -> dict[str, Any]:
    """The answer of the route for the named places (module docstring); `now` is the hub's time of the links'
    `watch` and `untold` (with the devices' `online_seconds`, ADR-608); with `auto_fix` (the feature
    `auto_fix_conflicts` on, ADR-1088 section 10) each place's link carries `auto_fix`, as the involvement read does."""
    wgs = list(dict.fromkeys(place[0] for place in places))
    readable = _readable(connection, user, wgs)
    wanted = [place for place in dict.fromkeys(places) if place[0] in readable]
    named = _named(connection, wanted)
    found: list[dict[str, Any]] = []
    order: list[str] = []
    for wg, epoch, tag in (place for place in wanted if place in named):
        answer = involvement.read(connection, wg, epoch, tag, now=now, online_seconds=online_seconds, auto_fix=auto_fix)
        found.append({"wg_id": str(wg), "org_id": str(readable[wg]), "epoch": epoch, "tag": tag, "answer": answer})
        order.extend(task["task_id"] for task in answer["tasks"])
    ids = list(dict.fromkeys(order))
    rows = {str(row[0]): row for row in connection.execute(_TASKS, (OPENED_MAX, ids)).fetchall()} if ids else {}
    return {
        "places": found,
        "tasks": [_task(rows[task]) for task in ids if task in rows],
        "unread": sorted(str(wg) for wg in wgs if wg not in readable),
    }
