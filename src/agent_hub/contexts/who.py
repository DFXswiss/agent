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

The work is one statement for the rights of every named workgroup (`rights.readable_wgs`: the caller's own access and
the support release, whose first accesses a second one records), one read of every named place
(`involvement.read_places`: one statement each for the links, the rows, the tasks and their sessions, the link facts
once for all links) and one for the answer's tasks, and one more only where an `off` of another workgroup holds a named
link (`automerge.holding.for_reader`) - never a statement per workgroup, place or task (E-87, owner order of
2026-12-16); no GitHub call.

With `before` or `limit` the answer is one page of the tasks of all named places together, newest first, with
`next_before` and `total` (`agent_hub.contexts.took_part`): `tasks` in the order of the page, and `places` only the
tags a link or a task of the page names.

`made=1` asks for that page and for what decides who answers for the pull request, whatever the page: `made`, the oldest
rows in which a session created or adopted it, each with its place, and `made_tasks`, the tasks (as in `tasks`) of the
first `took_part.MADE_MAX` candidates in the order the client weighs them - those rows, then the links of devices, then
the links of persons, the oldest first. The links themselves stand on every page. With it `limit=0` asks for that alone,
without a task of the page. `sort=oldest` asks for the page in the order the other way round.

`POST /v1/me/pr-involvement` with a body `{at, before, limit, made, sort}` answers the same page for up to
`PLACES_POSTED` tags: an address carries no more than the `PLACES_MAX` of the `GET`, and a pull request read in several
requests has no order and no total. It writes nothing but its audit row.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from agent_hub.automerge import holding
from agent_hub.contexts import involvement, took_part
from agent_hub.events import paging
from agent_hub.events.read import stored_json
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
PLACES_MAX = 200
"""The tags the address of one request names at most (`at`)."""
PLACES_POSTED = 1000
"""The tags the body of one request names at most."""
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


def _candidates(page: took_part.Page) -> list[str]:
    """The tasks that may answer for the pull request (module docstring, `made_tasks`)."""
    links = [answer["link"] for answer in page.answers.values() if answer["link"] is not None]
    links.sort(key=lambda link: (link["linked_by"] is not None, link["created_at"]))
    tasks = [row["task_id"] for _place, row in page.made or []] + [link["task_id"] for link in links]
    return list(dict.fromkeys(tasks))[: took_part.MADE_MAX]


def lookup(
    connection: Connection,
    user: UUID,
    places: list[Place],
    *,
    now: Any,
    online_seconds: int,
    page: paging.Window | None = None,
    made: bool = False,
    oldest: bool = False,
) -> dict[str, Any]:
    """The answer of the route for the named places (module docstring); `now` is the hub's time of the links'
    `watch` and `untold` (with the devices' `online_seconds`, ADR-608); with `page` that page of the tasks (`oldest`:
    in the order `sort=oldest`), and with `made` beside it what decides who answers for the pull request."""
    wgs = list(dict.fromkeys(place[0] for place in places))
    readable = rights.readable_wgs(connection, user, wgs)
    wanted = [place for place in dict.fromkeys(places) if place[0] in readable]
    extra: dict[str, Any] = {}
    order: list[str] = []
    candidates: list[str] = []
    if page is None:
        answers = involvement.read_places(connection, wanted, now=now, online_seconds=online_seconds, named_only=True)
    else:
        part = took_part.read(
            connection, wanted, page, now=now, online_seconds=online_seconds, made=made, oldest=oldest
        )
        answers, extra = part.answers, part.extra()
        order.extend(str(task) for task in part.tasks)
        if part.made is not None:
            candidates = _candidates(part)
            extra["made"] = [
                {"wg_id": str(wg), "epoch": epoch, "tag": tag, "row": row} for (wg, epoch, tag), row in part.made
            ]
    holding.for_reader(connection, user, ((place[0], answer["link"] or {}) for place, answer in answers.items()))
    found: list[dict[str, Any]] = []
    for (wg, epoch, tag), answer in answers.items():
        found.append({"wg_id": str(wg), "org_id": str(readable[wg]), "epoch": epoch, "tag": tag, "answer": answer})
        order.extend(task["task_id"] for task in answer["tasks"])
    ids = list(dict.fromkeys(order))
    asked = list(dict.fromkeys([*ids, *candidates]))
    rows = {str(row[0]): row for row in connection.execute(_TASKS, (OPENED_MAX, asked)).fetchall()} if asked else {}
    if "made" in extra:
        # only tasks of a workgroup the caller reads, as every other task of the answer
        extra["made_tasks"] = [_task(rows[task]) for task in candidates if task in rows and rows[task][2] in readable]
    return {
        "places": found,
        "tasks": [_task(rows[task]) for task in ids if task in rows],
        "unread": sorted(str(wg) for wg in wgs if wg not in readable),
        **extra,
    }
