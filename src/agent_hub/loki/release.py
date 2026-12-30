"""The release of a workgroup for production logs and its record of log queries (ADR-775 section 3; 03-api.md section
4.5 `GET`/`PUT /v1/workgroups/{wg}/logs`).

- **Release** (`set_release`, `org:admin` of the workgroup's organization, not on an archived workgroup): `enabled`
  switches `enabled` of the workgroup's row of `hub.logs_release` and records who changed it and when; the row stays
  when the release is switched off (the hub deletes nothing it received, rule E-66), and nothing is released by
  default (no row). A change is audited as `logs.release` (`{enabled}`); the same state again changes nothing
  (`unchanged`).
- **View** (`view`, `wg:read`): whether the workgroup is released (by whom, since when), whether the hub holds a login
  at the log store at all (`configured`), and the record of its log queries, newest first and paged (ADR-086 section
  2, key `(started_at, operation_id/attempt)`; a page with the bounded `total`, `agent_hub.events.tally`): task,
  session, task owner, the person of the turn, the LogQL text, the time range, limit and direction, the outcome and the
  number of entries - never a log line. A page takes the order, a search in the LogQL text and the filter `outcome`;
  under a search or the filter it names no total (`agent_hub.events.views`). The readers of the workgroup see the same
  queries in the history of its tasks already; this is their one list.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.events import paging, views
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
QUERIES_CAP = 200
"""The rows of the capped answer of an old client (no `before`, no `limit`)."""
_LISTED = (
    "operation_id, attempt, task_id, session_id, owner_id, triggered_by, logql, range_start, range_end, row_limit,"
    " direction, outcome, entries, started_at, finished_at"
)
"""The columns of a log query as `_query` reads them."""
_SOURCE = views.Source(
    table="hub.log_query",
    columns=_LISTED,
    where="wg_id = %(wg)s",
    at="started_at",
    keys=("operation_id", "attempt"),
    searched=("logql",),
    tied=True,
)
"""The record of a workgroup; every reader of the workgroup sees each of these columns of every row. Its index
`log_query_wg` ends with the operation: only the at most four attempts of one operation can tie in it."""
OUTCOMES = {
    "running": "outcome IS NULL",
    **{name: f"outcome = '{name}'" for name in ("ok", "params_invalid", "upstream_error", "timeout")},
}
"""The filter `outcome`: `running` for a query without one yet, else the stored outcome (migration
`0106_production_logs`)."""


def _time(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _key(text: str) -> tuple[UUID, int]:
    """The row key of a cursor: `<operation_id>/<attempt>`."""
    operation, _, attempt = text.partition("/")
    if not attempt.isdigit():
        raise ValueError("key")
    return UUID(operation), int(attempt)


def window(before: str | None, limit: str | None, asked: views.View = views.PLAIN) -> paging.Window:
    """The window of a request for the log queries in the view `asked`."""
    return views.window(asked, before, limit, QUERIES_CAP, _key)


def _release(connection: Connection, wg: UUID) -> dict[str, Any]:
    row = connection.execute(
        "SELECT set_by, set_at FROM hub.logs_release WHERE wg_id = %s AND enabled", (wg,)
    ).fetchone()
    if row is None:
        return {"released": False, "set_by": None, "set_at": None}
    return {"released": True, "set_by": str(row[0]), "set_at": _time(row[1])}


def _query(row: tuple[Any, ...]) -> dict[str, Any]:
    (operation, attempt, task, session, owner, triggered_by, logql, start, end, limit, direction, outcome, entries,
     started, finished) = row  # fmt: skip
    return {
        "operation_id": str(operation),
        "attempt": attempt,
        "task_id": str(task),
        "session_id": str(session),
        "owner_id": str(owner),
        "triggered_by": None if triggered_by is None else str(triggered_by),
        "query": logql,
        "start": _time(start),
        "end": _time(end),
        "limit": limit,
        "direction": direction,
        "outcome": outcome,
        "entries": entries,
        "started_at": _time(started),
        "finished_at": _time(finished),
    }


def view(
    connection: Connection, wg: UUID, *, configured: bool, page: paging.Window, asked: views.View = views.PLAIN
) -> dict[str, Any]:
    """The answer of `GET /v1/workgroups/{wg}/logs` (module docstring) in the view `asked`, which made `page`
    (`window`); the caller checked `wg:read`."""
    found = views.read(connection, _SOURCE, {"wg": wg}, page, asked)
    return {
        **_release(connection, wg),
        "configured": configured,
        "queries": [_query(row) for row in found.rows],
        **page.extra(found.last),
        **found.fields,
    }


def set_release(connection: Connection, user: UUID, wg: UUID, enabled: bool, now: datetime) -> dict[str, Any]:
    """`PUT /v1/workgroups/{wg}/logs` (module docstring) inside the caller's transaction."""
    org = rights.wg_org(connection, wg)
    if org is None:
        raise HubError("not_found")
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if rights.wg_archived(connection, wg):
        raise HubError("forbidden")
    current = connection.execute("SELECT enabled FROM hub.logs_release WHERE wg_id = %s FOR UPDATE", (wg,)).fetchone()
    if (current is not None and current[0]) == enabled:
        unchanged()
        return _release(connection, wg)
    connection.execute(
        "INSERT INTO hub.logs_release (wg_id, org_id, enabled, set_by, set_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (wg_id) DO UPDATE SET enabled = EXCLUDED.enabled, set_by = EXCLUDED.set_by,"
        " set_at = EXCLUDED.set_at",
        (wg, org, enabled, user, now),
    )
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action="logs.release",
            result="ok",
            org_id=org,
            wg_id=wg,
            target_kind="workgroup",
            target_id=str(wg),
            detail={"enabled": enabled},
        ),
    )
    return _release(connection, wg)
