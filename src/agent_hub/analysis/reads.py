"""Usage, audit, operations and metrics of one workgroup for devices (KOR-53, ADR-097 section 4; 03-api.md section 6.1).

`GET /v1/device/workgroups/{wg}/usage|audit|operations|metrics` (right `device:wg`: the device is assigned to the
workgroup; an unknown or foreign workgroup is `404 not_found`). They serve the session read tools `get_usage`,
`list_audit`, `list_workgroup_operations` and `get_metrics` (03-api.md section 8.1); the runner decides which person
may read the workgroup (ADR-089) and checks every row again. The hub only reads existing tables - plaintext metadata
(IDs, numbers, states, times, audit codes), never content - and changes no audit or billing logic.

- **Period.** `since`/`until` (ISO-8601 UTC with milliseconds): `until` defaults to now, `since` is required for usage
  and metrics and defaults to `MAX_DAYS` before `until` for audit and operations (no list or count spans more);
  `since < until` and at most `MAX_DAYS` apart, else `400 request_invalid` with the pointer.
- **Usage** (`by` `session` or `task`, default `task`): the sessions of the workgroup **started** in the period, each
  with its whole counters (`hub.usage_counter`), its charged amount (`hub.charge`, any time), its runtime (creation to
  end, or to now while it runs) and its operation counts (all, and those that ended `failed`, `denied`, `rejected` or
  `expired`); by task the sums per task (the page's tasks are chosen first, then only their sessions are summed). Rows
  newest first (sessions by creation, tasks by the task's creation), at most `limit` (default 50, max 200) with the
  cursor `next_before` of `agent_hub.device.tasks`; `total` sums the whole period on the first page (null with
  `before`, so paging does not aggregate the period again). Every figure comes from the kept figures per session
  (`agent_hub.analysis.figures`, V54), so no read counts an operation or a charge. A session names what it does as
  stored (`meaning`, `agent_hub.sessions.work.served`, ADR-4759) beside the state its device reported last.
- **Audit**: the rows of the workgroup (`wg_id` = the workgroup, in its organization) newest first by `seq`, filtered
  by period, action (the action or a dotted group, as `agent_hub.audit.query`), task and session; the cursor of
  `agent_hub.audit.query`. Rows as the hash covers them, except that a row's `detail` keeps at most `MAX_DETAIL_KEYS`
  entries (the most a session sees, ADR-097 section 3): first those of `FIRST_DETAIL_KEYS` (what the row is about),
  then the key the value of `reason` names when the detail has it (the fact a waiting `pr.auto_merge` row waits for,
  ADR-695 section 10 point 6), then the others by key order. `group_by=action`: the counts per action and result of
  the filtered rows instead (largest first, at most `LIST_MAX` groups, `truncated`). Both read through the kept counts
  of `agent_hub.audit.counts` (V54); only the counts of one task or session read its rows.
- **Operations**: the operation rows of every task of the workgroup newest first (`created_at DESC, id DESC`),
  filtered by period, type and state (`operations_statement`); `group_by=type`: the counts per type, state and error
  code instead, from the kept counts per hour and day (`agent_hub.analysis.counts`, V54). `view` reads why VM starts of
  the workgroup got no VM, or the devices of its test VMs, instead (`agent_hub.analysis.starts`).
- **Metrics**: the series of `agent_hub.monitoring.read.series` for a session, workgroup VM or work VM of the workgroup
  (any other entity `404 not_found`), at most `MAX_POINTS` points.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import compat
from agent_hub.analysis import counts, figures
from agent_hub.audit import counts as audit_counts
from agent_hub.audit import query as audit_query
from agent_hub.audit.period import query_time
from agent_hub.crypto.encoding import format_time
from agent_hub.device.access import DeviceView, OrgView
from agent_hub.device.tasks import decode_cursor, encode_cursor
from agent_hub.errors import HubError
from agent_hub.monitoring import read as monitoring
from agent_hub.sessions import work

Connection = psycopg.Connection[Any]
LIST_DEFAULT = 50
LIST_MAX = 200
MAX_DAYS = 92
MAX_POINTS = 1000
MAX_DETAIL_KEYS = 16
FIRST_DETAIL_KEYS = ("event", "reason", "code", "attempt", "state")
"""The detail keys that say what an audit row is about, kept before the others (module docstring)."""
BY = ("task", "session")
ENTITY_KINDS = ("session", "vm", "workvm")
FAILED_STATES = ("failed", "denied", "rejected", "expired")
"""The states the figures of a session count as failed (`hub.session_figure_operation`)."""
OPERATION_STATES = frozenset(
    {"received", "rejected", "accepted", "duplicate", "denied", "executing", "succeeded", "failed", "expired"}
)


@dataclass(frozen=True)
class Period:
    since: datetime
    until: datetime


def _invalid(name: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [f"/{name}"]})


def period(
    params: Mapping[str, str | None],
    now: datetime,
    *,
    since_required: bool,
    max_span: timedelta = timedelta(days=MAX_DAYS),
) -> Period:
    """The checked period of a request (module docstring): `since` before the end and at most `max_span` before it
    (`MAX_DAYS` days unless the caller names another span, e.g. the log queries of ADR-775); times read as every audit
    read does (`agent_hub.audit.period.query_time`)."""
    since, until = query_time(params, "since"), query_time(params, "until")
    end = now if until is None else until
    if since is None:
        if since_required:
            raise _invalid("since")
        since = end - max_span
    elif since >= end or end - since > max_span:
        raise _invalid("since")
    return Period(since, end)


def workgroup(connection: Connection, view: DeviceView, wg: UUID) -> UUID:
    """The organization of an assigned workgroup (`404 not_found` otherwise)."""
    row = connection.execute("SELECT org_id FROM hub.wg WHERE id = %s", (wg,)).fetchone()
    if row is None or not view.reads_wg(wg):
        raise HubError("not_found")
    return UUID(str(row[0]))


def member_org(connection: Connection, view: DeviceView, wg: UUID) -> OrgView:
    """What the device sees of the organization of an assigned workgroup (`404 not_found` otherwise)."""
    found = view.org(workgroup(connection, view, wg))
    if found is None:
        raise HubError("not_found")
    return found


def _workgroup_and_code(connection: Connection, view: DeviceView, wg: UUID) -> bool:
    """`workgroup`'s check in the same statement, extended by whether the reading device knows `runner_outdated`
    (`agent_hub.compat.KNOWS_COLUMN`, a probe of `hub.device`'s primary key): no statement is added (ADR-1191)."""
    row = connection.execute(
        f"SELECT org_id, {compat.KNOWS_COLUMN} FROM hub.wg WHERE id = %s", (*compat.knows_params(view.device_id), wg)
    ).fetchone()
    if row is None or not view.reads_wg(wg):
        raise HubError("not_found")
    return bool(row[1])


def _figures(values: tuple[Any, ...]) -> dict[str, int]:
    return {name: int(value) for name, value in zip(figures.FIGURES, values, strict=True)}


def tasks_statement(cursor: str) -> str:
    """The statement of one page of the tasks with a session the workgroup started in the period. It names the
    workgroup of the task as well, which is that of each of its sessions: the index `task_wg` then holds only the tasks
    of the workgroup, in the page's order; without it the statement read every task of the platform (V54). A task is
    created before its sessions, so none after the period can be on the page and the index is read from its end on; the
    day more covers hub processes whose clocks differ."""
    return (
        "SELECT id, created_at FROM hub.task WHERE wg_id = %(wg)s AND created_at < %(until)s + interval '1 day'"
        " AND id IN (SELECT task_id FROM hub.session WHERE wg_id = %(wg)s AND created_at >= %(since)s"
        f" AND created_at < %(until)s){cursor} ORDER BY created_at DESC, id DESC LIMIT %(limit)s"
    )


def usage(
    connection: Connection,
    view: DeviceView,
    wg: UUID,
    when: Period,
    *,
    by: str,
    before: str | None,
    limit: int,
    now: datetime,
) -> dict[str, Any]:
    """The usage of the workgroup in the period (module docstring)."""
    workgroup(connection, view, wg)
    params: dict[str, Any] = {"wg": wg, "since": when.since, "until": when.until, "limit": limit + 1}
    total = None
    cursor = ""
    if before is None:
        sessions, tasks, sums = figures.total(connection, wg, when.since, when.until, now)
        total = {"sessions": sessions, "tasks": tasks, **_figures(sums)}
    else:
        params["at"], params["id"] = decode_cursor(before)
        cursor = " AND (created_at, id) < (%(at)s, %(id)s)"
    if by == "session":
        # the page's sessions first (the order of the index `session_wg`), then the figures of only these
        found = connection.execute(
            "SELECT id, task_id, parent_session_id, depth, state, model_id, created_at, ended_at, meaning"
            " FROM hub.session"
            f" WHERE wg_id = %(wg)s AND created_at >= %(since)s AND created_at < %(until)s{cursor}"
            " ORDER BY created_at DESC, id DESC LIMIT %(limit)s",
            params,
        ).fetchall()
        each = figures.of_sessions(connection, [item[0] for item in found[:limit]], now)
        rows = [
            {
                "session_id": str(item[0]),
                "task_id": str(item[1]),
                "parent_session_id": None if item[2] is None else str(item[2]),
                "depth": item[3],
                "state": item[4],
                "meaning": work.served(item[4], item[8]),
                "model_id": item[5],
                "created_at": format_time(item[6]),
                "ended_at": None if item[7] is None else format_time(item[7]),
                **_figures(each[item[0]]),
            }
            for item in found[:limit]
        ]
        keys = [(item[6], item[0]) for item in found[:limit]]
    else:
        # the page's tasks first, then the figures of only their sessions; never prepared, as `figures.of_tasks`
        found = connection.execute(tasks_statement(cursor), params, prepare=False).fetchall()
        page = [item[0] for item in found[:limit]]
        by_task = figures.of_tasks(connection, wg, page, when.since, when.until, now=now)
        rows = [
            {
                "task_id": str(item[0]),
                "created_at": format_time(item[1]),
                "sessions": by_task[item[0]][0],
                **_figures(by_task[item[0]][1]),
            }
            for item in found[:limit]
        ]
        keys = [(item[1], item[0]) for item in found[:limit]]
    return {
        "workgroup_id": str(wg),
        "since": format_time(when.since),
        "until": format_time(when.until),
        "by": by,
        "total": total,
        "rows": rows,
        "next_before": encode_cursor(*keys[-1]) if len(found) > limit else None,
    }


def detail_entries(detail: Mapping[str, Any]) -> dict[str, Any]:
    """At most `MAX_DETAIL_KEYS` entries of an audit row's detail: `FIRST_DETAIL_KEYS`, then the key `reason` names,
    then the others by key order (module docstring)."""
    named = detail.get("reason")
    first = [key for key in dict.fromkeys((*FIRST_DETAIL_KEYS, named)) if isinstance(key, str) and key in detail]
    rest = sorted(key for key in detail if key not in first)
    return {key: detail[key] for key in (first + rest)[:MAX_DETAIL_KEYS]}


def audit(
    connection: Connection,
    view: DeviceView,
    wg: UUID,
    when: Period,
    *,
    filters: Mapping[str, Any],
    before: str | None,
    limit: int,
    grouped: bool = False,
) -> dict[str, Any]:
    """The audit rows of the workgroup (module docstring); `filters` from `audit_query.parse_filters` without `wg` and
    `actor`; `grouped`: the counts per action and result instead."""
    org = workgroup(connection, view, wg)
    action, task, session = (filters.get(name) for name in ("action", "task", "session"))
    if grouped:
        since, until, most = when.since, when.until, LIST_MAX + 1
        if task is None and session is None:
            counted = audit_counts.grouped(connection, org, wg, since, until, action=action, limit=most)
        else:
            scope = {"task": task, "session": session}
            counted = audit_counts.scoped(connection, org, wg, since, until, action=action, limit=most, **scope)
        groups = [dict(zip(("action", "result", "count"), item, strict=True)) for item in counted[:LIST_MAX]]
        return {"groups": groups, "truncated": len(counted) > LIST_MAX}
    found = audit_counts.page(
        connection,
        org,
        wg,
        when.since,
        when.until,
        action=action,
        task=task,
        session=session,
        before=None if before is None else audit_query.decode_before(before),
        limit=limit + 1,
    )
    rows = [audit_query.row(record) for record in found[:limit]]
    for row in rows:
        row["detail"] = detail_entries(row["detail"])
    return {"rows": rows, "next_before": audit_query.encode_before(rows[-1]["seq"]) if len(found) > limit else None}


_OPERATION_COLUMNS = ("id", "task_id", "session_id", "type", "state", "error_code", "created_at", "finished_at")


def operations_statement(*, op_type: str | None, state: str | None, cursor: str) -> str:
    """The statement of one page of operations. Each form reads its rows in the page's order from one index and stops at
    the page, so a type or state that is rare in the period, or does not occur, reads no other operation (V54): without
    a filter `operation_wg`, with a state alone `operation_wg_state`, with a type `operation_wg_type`, once per state of
    `OPERATION_STATES` (or the one given), since that index orders the operations of a type within each state: the page
    is chosen from the index alone and only its own rows are read from the table (with nine states those were up to nine
    pages of rows, ADR-1191)."""
    order = "ORDER BY created_at DESC, id DESC LIMIT %(limit)s"
    period = f"created_at >= %(since)s AND created_at < %(until)s{cursor}"
    columns = ", ".join(_OPERATION_COLUMNS)
    if op_type is None:
        only = "" if state is None else " AND state = %(state)s"
        return f"SELECT {columns} FROM hub.operation WHERE wg_id = %(wg)s{only} AND {period} {order}"
    page = ", ".join(f"page.{name}" for name in _OPERATION_COLUMNS)
    return (
        f"SELECT {page} FROM (SELECT key.id FROM unnest(%(states)s::text[]) AS known (name) CROSS JOIN LATERAL"
        " (SELECT created_at, id FROM hub.operation WHERE wg_id = %(wg)s AND type = %(type)s AND state = known.name"
        f" AND {period} {order}) AS key ORDER BY key.created_at DESC, key.id DESC LIMIT %(limit)s) AS chosen"
        f" CROSS JOIN LATERAL (SELECT {columns} FROM hub.operation WHERE id = chosen.id OFFSET 0) AS page"
        " ORDER BY page.created_at DESC, page.id DESC"
    )


def operations(
    connection: Connection,
    view: DeviceView,
    wg: UUID,
    when: Period,
    *,
    op_type: str | None,
    state: str | None,
    before: str | None,
    limit: int,
    grouped: bool = False,
) -> dict[str, Any]:
    """The operations of every task of the workgroup (module docstring); `grouped`: the counts per type, state and
    error code instead."""
    # `runner_outdated` in the form the reading device knows (`agent_hub.compat`), read with the workgroup's check
    knows = _workgroup_and_code(connection, view, wg)
    if grouped:
        counted = counts.grouped(
            connection, wg, when.since, when.until, op_type=op_type, state=state, limit=LIST_MAX + 1
        )
        names = ("type", "state", "error_code", "count")
        groups = [dict(zip(names, item, strict=True)) for item in counted[:LIST_MAX]]
        return {"groups": device_groups(groups, knows=knows), "truncated": len(counted) > LIST_MAX}
    params: dict[str, Any] = {"wg": wg, "since": when.since, "until": when.until, "limit": limit + 1}
    cursor = ""
    if before is not None:
        params["at"], params["id"] = decode_cursor(before)
        cursor = " AND (created_at, id) < (%(at)s, %(id)s)"
    params.update(type=op_type, state=state)
    params["states"] = sorted(OPERATION_STATES) if state is None else [state]
    found = connection.execute(operations_statement(op_type=op_type, state=state, cursor=cursor), params).fetchall()
    rows = [
        {
            "operation_id": str(item[0]),
            "task_id": str(item[1]),
            "session_id": str(item[2]),
            "type": item[3],
            "state": item[4],
            "error_code": compat.device_code(item[5], knows=knows, op_type=item[3]),
            "created_at": format_time(item[6]),
            "finished_at": None if item[7] is None else format_time(item[7]),
        }
        for item in found[:limit]
    ]
    last = found[limit - 1] if len(found) > limit else None
    return {"operations": rows, "next_before": None if last is None else encode_cursor(last[6], last[0])}


def device_groups(groups: list[dict[str, Any]], *, knows: bool) -> list[dict[str, Any]]:
    """The groups of `operations` with `runner_outdated` in the form the device knows (`compat.device_code`): a group
    whose translated key equals another one's is merged into it with the sum of both counts, so a device that does not
    know the code reads each (type, state, error code) once; the order of the largest count first (ties by the
    values) holds again."""
    merged: dict[tuple[Any, Any, Any], int] = {}
    for group in groups:
        code = compat.device_code(group["error_code"], knows=knows, op_type=group["type"])
        key = (group["type"], group["state"], code)
        merged[key] = merged.get(key, 0) + int(group["count"])
    # as the statement orders them: count descending, then the values ascending with null last
    ordered = sorted(merged.items(), key=lambda item: (-item[1], *((v is None, str(v)) for v in item[0])))
    return [{"type": key[0], "state": key[1], "error_code": key[2], "count": count} for key, count in ordered]


def _groups(
    connection: Connection, table: str, columns: tuple[str, ...], clauses: list[str], params: list[Any]
) -> dict[str, Any]:
    """The counts of the filtered rows per value of `columns`, largest first (ties by the values), at most
    `LIST_MAX` groups (`truncated` when there are more)."""
    names = ", ".join(columns)
    found = connection.execute(
        f"SELECT {names}, count(*) FROM {table} WHERE {' AND '.join(clauses)} GROUP BY {names}"
        f" ORDER BY count(*) DESC, {names} LIMIT %s",
        (*params, LIST_MAX + 1),
    ).fetchall()
    groups = [{**dict(zip(columns, item[:-1], strict=True)), "count": int(item[-1])} for item in found[:LIST_MAX]]
    return {"groups": groups, "truncated": len(found) > LIST_MAX}


def metrics(
    connection: Connection, view: DeviceView, wg: UUID, params: Mapping[str, str | None], now: datetime
) -> dict[str, Any]:
    """The series of an entity of the workgroup (module docstring)."""
    workgroup(connection, view, wg)
    when = period(params, now, since_required=True)
    if params.get("entity_kind") not in ENTITY_KINDS:
        raise _invalid("entity_kind")
    query = monitoring.parse_series(
        {
            "entity_kind": params.get("entity_kind"),
            "entity_id": params.get("entity_id"),
            "metric": params.get("metric"),
            "from": format_time(when.since),
            "to": format_time(when.until),
            "step": params.get("step"),
        },
        now,
    )
    if query.points > MAX_POINTS:
        raise _invalid("step")
    if monitoring.entity_wg(connection, query.entity_kind, query.entity_id) != wg:
        raise HubError("not_found")
    return {
        "entity_kind": query.entity_kind,
        "entity_id": query.entity_id,
        "metric": query.metric,
        **monitoring.series(connection, query, now),
    }
