"""Reading whiteboards (03-api.md section 4.9): the entry list and the history of one entry. Metadata and signed,
encrypted events only - the text exists only inside the events (KONZEPT section 12, ADR-003).

**Visibility.** A user sees an entry of the org level while an active member of its org (`org:member`) and an entry of
the workgroup or task level while reading its workgroup (`wg:read`, which needs active membership as well).

**List** (`list_entries`): the visible entries, optionally filtered by `org`, `wg`, `task` and `level`, newest first
(`created_at DESC, id DESC`), at most `limit` (default 50, max 200) with the opaque cursor `next_before` of the other
lists, and `total`, the number of entries the filters select whatever the page, counted up to `TOTAL_MAX` (that figure
means "that many or more"). Deleted entries are listed with `deleted: true`. `latest_event` is the scope position of the
entry's newest projected event. With `events` each entry also carries `events`, the one to three stored events that say
what it is now, ascending: the creating `whiteboard.entry`, its newest `whiteboard.edit` and its `whiteboard.delete`
(contracts/changes/LISTS-HUB-PARTS.md); such a page holds at most `PAGE_BYTES` stored bytes beyond its first entry, so
it may end before `limit`, and `next_before` goes on behind it. The routes check the named filters first (`404 not_found` for an org the caller is not a
member of, a workgroup it does not read or a task of such a workgroup).

**History** (`history`): exactly the events the projection applied, ascending: the creating `whiteboard.entry` and the
`whiteboard.edit`/`whiteboard.delete` events of the entry in its scope and task up to the latest projected event
(`agent_hub.whiteboards.projection`: unprojected events with the same `ref` are not part of the entry's history); at
most `HISTORY_MAX` events, `truncated: true` when the cap cut the history. With `before=<scope_seq>` and/or `limit`
(ADR-086 section 2) one page of these events **newest first** below `before` (default 50, max 200) with
`next_before`, the `scope_seq` of the last returned event when older ones exist (else None), and `total`, the number of
these events whatever the page, counted up to `TOTAL_MAX`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.device.tasks import decode_cursor, encode_cursor
from agent_hub.events.read import stored_json
from agent_hub.sessions.rows import as_json
from agent_hub.whiteboards.projection import DELETE, EDIT, ORG, TASK, WORKGROUP

Connection = psycopg.Connection[Any]
LIST_DEFAULT = 50
LIST_MAX = 200
TOTAL_MAX = 10001
"""The highest figure of `total`: a count ends there, so its cost has an end as well."""
HISTORY_MAX = 10000
PAGE_BYTES = 1024 * 1024
"""The most stored bytes of events on a page of the list with `events`, beyond those of its first entry."""
MAX_SEQ = 10**16
"""Above every `scope_seq` (the paged history without `before` starts at the newest event)."""
_FIELDS = ("entry_id", "org_id", "level", "wg_id", "task_id", "author_id", "created_at", "updated_at", "deleted")
_ORGS = (
    "SELECT m.org_id FROM hub.org_member m WHERE m.principal_id = %(user)s AND m.kind = 'user'"
    " AND m.removed_seq IS NULL"
)
"""The organizations whose org level the user reads."""
_WORKGROUPS = (
    "SELECT g.org_id, g.id AS wg_id FROM hub.wg_access a JOIN hub.wg g ON g.id = a.wg_id"
    " JOIN hub.org_member m ON m.org_id = g.org_id AND m.principal_id = a.user_id AND m.kind = 'user'"
    " AND m.removed_seq IS NULL WHERE a.user_id = %(user)s AND a.revoked_seq IS NULL"
)
"""The workgroups whose workgroup and task level the user reads."""
_PROJECTED = (
    "FROM hub.event e JOIN hub.event c ON c.id = %(created)s JOIN hub.event l ON l.id = %(latest)s"
    " WHERE e.scope_id = c.scope_id AND (e.id = c.id OR (e.kind = ANY(%(kinds)s) AND e.ref = c.ref"
    " AND e.task_id IS NOT DISTINCT FROM c.task_id AND e.scope_seq > c.scope_seq AND e.scope_seq <= l.scope_seq))"
)
"""The events `e` the projection applied to an entry: what the history lists and counts."""
_SHOWN = (
    "SELECT w.id, v.id, v.size + octet_length(v.header_text) + 64 FROM hub.whiteboard_entry w"
    " JOIN hub.event c ON c.id = w.created_event_id JOIN hub.event l ON l.id = w.latest_event_id"
    " CROSS JOIN LATERAL (SELECT c.id, c.size, c.header_text"
    " UNION ALL SELECT l.id, l.size, l.header_text WHERE l.id <> c.id"
    " UNION ALL (SELECT e.id, e.size, e.header_text FROM hub.event e WHERE w.deleted AND e.scope_id = c.scope_id"
    " AND e.kind = 'whiteboard.edit' AND e.ref = c.ref AND e.task_id IS NOT DISTINCT FROM c.task_id"
    " AND e.scope_seq > c.scope_seq AND e.scope_seq < l.scope_seq ORDER BY e.scope_seq DESC LIMIT 1)) v"
    " WHERE w.id = ANY(%s)"
)
"""The events that say what an entry is now, with their bytes: the latest one is the newest edit or the delete, so only a
deleted entry needs its newest edit looked up."""
_STORED = "SELECT id, scope_seq, received_at, header_text, ct, sig FROM hub.event WHERE id = ANY(%s)"


@dataclass(frozen=True)
class Filters:
    """The filters of `GET /v1/whiteboards` (None: not filtered)."""

    org: UUID | None = None
    wg: UUID | None = None
    task: UUID | None = None
    level: str | None = None


@dataclass(frozen=True)
class Entry:
    """What the history needs of an entry."""

    id: UUID
    org_id: UUID
    level: str
    wg_id: UUID | None
    task_id: UUID | None
    created_event_id: UUID
    latest_event_id: UUID


def _places(filters: Filters) -> list[tuple[str, str, str]]:
    """The places whose entries the filters select, per level: `(the places the user reads, the entries of one of them,
    what the index orders them by before their time)`. A place is one range of an index that holds its entries newest
    first - `whiteboard_entry_scope` for the org level, the workgroup level and one task, `whiteboard_entry_tasks` for
    the task level of a workgroup -, so neither the page nor the count reads an entry the user does not see."""
    found = []
    orgs, workgroups = _ORGS, _WORKGROUPS
    if filters.org is not None:
        orgs += " AND m.org_id = %(org)s"
        workgroups += " AND g.org_id = %(org)s"
    if filters.wg is not None:
        workgroups += " AND g.id = %(wg)s"
    if filters.level in (None, ORG) and filters.wg is None and filters.task is None:
        entries = "w.org_id = p.org_id AND w.level = 'org' AND w.wg_id IS NULL AND w.task_id IS NULL"
        found.append((orgs, entries, "w.wg_id, w.task_id, "))
    if filters.level in (None, WORKGROUP) and filters.task is None:
        entries = "w.org_id = p.org_id AND w.level = 'workgroup' AND w.wg_id = p.wg_id AND w.task_id IS NULL"
        found.append((workgroups, entries, "w.task_id, "))
    if filters.level in (None, TASK) and filters.task is None:
        found.append((workgroups, "w.level = 'task' AND w.wg_id = p.wg_id", ""))
    if filters.level in (None, TASK) and filters.task is not None:
        workgroups += " AND g.id = (SELECT t.wg_id FROM hub.task t WHERE t.id = %(task)s)"
        entries = "w.org_id = p.org_id AND w.level = 'task' AND w.wg_id = p.wg_id AND w.task_id = %(task)s"
        found.append((workgroups, entries, ""))
    return found


def _events(connection: Connection, entries: list[UUID]) -> list[list[dict[str, Any]]]:
    """The events of the entries (module docstring) as far as the page holds them, at least those of the first one."""
    of_entry: dict[UUID, list[UUID]] = {entry: [] for entry in entries}
    size = dict.fromkeys(entries, 0)
    for entry_id, event, stored in connection.execute(_SHOWN, (entries,)).fetchall():
        of_entry[entry_id].append(event)
        size[entry_id] += int(stored)
    kept: list[UUID] = []
    held = 0
    for entry_id in entries:
        held += size[entry_id]
        if kept and held > PAGE_BYTES:
            break
        kept.append(entry_id)
    wanted = [event for entry_id in kept for event in of_entry[entry_id]]
    found = {row[0]: stored_json(row[1:]) for row in connection.execute(_STORED, (wanted,)).fetchall()}
    return [sorted((found[event] for event in of_entry[kept_id]), key=lambda item: item["scope_seq"]) for kept_id in kept]


def list_entries(
    connection: Connection, user: UUID, filters: Filters, *, before: str | None, limit: int, events: bool = False
) -> dict[str, Any]:
    """A page of the visible entries (module docstring): the first entries of each place, merged."""
    params: dict[str, Any] = {"user": user, "limit": limit + 1}
    params.update(org=filters.org, wg=filters.wg, task=filters.task)
    below = ""
    if before is not None:
        params["at"], params["last"] = decode_cursor(before)
        below = " AND (w.created_at, w.id) < (%(at)s, %(last)s)"
    places = _places(filters)
    if not places:  # the named filters exclude each other, for example a task and the level of the workgroups
        return {"entries": [], "next_before": None, "total": 0}
    firsts = " UNION ALL ".join(
        f"SELECT f.created_at, f.id FROM ({place}) p CROSS JOIN LATERAL (SELECT w.created_at, w.id"
        f" FROM hub.whiteboard_entry w WHERE {entries}{below}"
        f" ORDER BY {order}w.created_at DESC, w.id DESC LIMIT %(limit)s) f"
        for place, entries, order in places
    )
    every = " UNION ALL ".join(
        f"SELECT 1 FROM ({place}) p CROSS JOIN LATERAL (SELECT 1 FROM hub.whiteboard_entry w WHERE {entries}"
        f" LIMIT {TOTAL_MAX}) f"
        for place, entries, _order in places
    )
    counted = f"SELECT count(*) FROM (SELECT 1 FROM ({every}) u LIMIT {TOTAL_MAX}) counted"
    found = connection.execute(
        "SELECT w.id, w.org_id, w.level, w.wg_id, w.task_id, w.author_id, w.created_at, w.updated_at, w.deleted,"
        f" e.scope_id, e.scope_seq FROM (SELECT u.id FROM ({firsts}) u ORDER BY u.created_at DESC, u.id DESC"
        " LIMIT %(limit)s) n JOIN hub.whiteboard_entry w ON w.id = n.id JOIN hub.event e ON e.id = w.latest_event_id"
        " ORDER BY w.created_at DESC, w.id DESC",
        params,
    ).fetchall()
    page = found[:limit]
    shown = _events(connection, [item[0] for item in page]) if events and page else []
    if shown:
        page = page[: len(shown)]
    entries: list[dict[str, Any]] = []
    for item in page:
        entry = {name: as_json(value) for name, value in zip(_FIELDS, item[:9], strict=True)}
        entry["latest_event"] = {"scope_id": str(item[9]), "scope_seq": int(item[10])}
        entries.append(entry)
    for entry, stored in zip(entries, shown, strict=False):
        entry["events"] = stored
    last: tuple[Any, ...] | None = page[-1] if len(found) > len(page) else None
    return {
        "entries": entries,
        "next_before": None if last is None else encode_cursor(last[6], last[0]),
        "total": int(cast(tuple[int], connection.execute(counted, params).fetchone())[0]),
    }


def entry(connection: Connection, entry_id: UUID) -> Entry | None:
    """The entry with this ID, None if unknown."""
    found = connection.execute(
        "SELECT id, org_id, level, wg_id, task_id, created_event_id, latest_event_id FROM hub.whiteboard_entry"
        " WHERE id = %s",
        (entry_id,),
    ).fetchone()
    return None if found is None else Entry(*found)


def history(
    connection: Connection, item: Entry, *, before: int | None = None, limit: int | None = None
) -> dict[str, Any]:
    """The projected events of the entry: ascending and capped, or one page newest first (module docstring)."""
    paged = before is not None or limit is not None
    count = (LIST_DEFAULT if limit is None else limit) if paged else HISTORY_MAX
    params = {
        "created": item.created_event_id,
        "latest": item.latest_event_id,
        "kinds": [EDIT, DELETE],
        "before": MAX_SEQ if before is None else before,
        "limit": count + 1,
    }
    rows = connection.execute(
        f"SELECT e.scope_seq, e.received_at, e.header_text, e.ct, e.sig {_PROJECTED}"
        + (" AND e.scope_seq < %(before)s ORDER BY e.scope_seq DESC" if paged else " ORDER BY e.scope_seq")
        + " LIMIT %(limit)s",
        params,
    ).fetchall()
    events = [stored_json(found) for found in rows[:count]]
    more = len(rows) > count
    if paged:
        counted = connection.execute(
            f"SELECT count(*) FROM (SELECT 1 {_PROJECTED} LIMIT {TOTAL_MAX}) counted", params
        ).fetchone()
        return {
            "events": events,
            "next_before": events[-1]["scope_seq"] if more else None,
            "total": int(cast(tuple[int], counted)[0]),
        }
    return {"events": events, "truncated": True} if more else {"events": events}


def is_org_level(item: Entry) -> bool:
    """The entry belongs to the org level (right `org:member`), else to a workgroup (`wg:read`)."""
    return item.level == ORG
