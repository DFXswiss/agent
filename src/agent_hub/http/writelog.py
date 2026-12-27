"""The audit guard of write requests (ADR-063 section 1): every `POST`, `PUT`, `PATCH` and `DELETE` that reached its
route leaves at least one committed audit row, and every refused one a committed row with a result other than `ok`.

The pipeline runs the route under `agent_hub.audit.recorder.recording()` and, before the answer leaves the hub, calls
`settle` in a worker thread:

* status < 400 and no committed row of the request: `request.write` (result `ok`). It is the audit of a route of
  `agent_hub.audit.generic_routes.GENERIC` and of a request its handler declared an unchanged repeat
  (`agent_hub.audit.recorder.unchanged`); for anything else it marks a defect, logged and counted in `UNAUDITED` (the
  hub test suite fails a test that produced one).
* status >= 400 and no committed row of the request whose result is not `ok`: `request.refused` in a transaction of its
  own (the route's transaction is rolled back by then), result `denied` (401, 403, 404), `failed` (>= 500) or
  `rejected` (other 4xx).

Both go through the windowed log of `agent_hub.http.readlog` (the first row of a key is written at once, repeats in its
window are counted in `audit.repeat`), so a device that pushes telemetry or retries does not flood the chain.

A route that stores something and audits nothing (`POST /v1/device/pr-watch`) records the first row of its key in its
own transaction with `append_first` and opens the window after its commit (`ReadLog.opened`). Storing that row then
needs no second durable commit and waits for no other writer of the audit log: while another transaction holds the audit
lock, the row is stored to wait for its place (`agent_hub.audit.readwait`, ADR-1191 V17). `settle` finds the request
recorded either way. Two waits stay. The route itself may take the audit lock before and wait for it: a report with a
conflict or an `auto_merge` item does so at its beginning, also when it audits nothing in the end
(`agent_hub.contexts.watch._lock`). And when `append_first` finds the key's window open, it writes nothing: if that
window has ended and the key has no open one when `settle` records the request (`ReadLog.admit`), `settle` writes the
row in a transaction of its own, a second commit.

Both rows carry the request's actor (`Principal.actor_kind`, the agent of an agent principal), the device of a device
principal, the organization, workgroup, task and session IDs the request named (path parameters of those names, else
single query parameters; UUIDv7 text only, never looked up), the last path parameter as target (for one piece of an
object, `{object}/chunks/{index}`, the object, `placement.write_target`) and the detail `{method, route, status, code,
piece?}` (`route` is the path template, never the requested path; `code` the error code of the answer, `ok` for a
success; `piece` the position of a refused piece, so each refused position is a row of its own). An accepted piece needs
no row of the pipeline: its route recorded its position in its own transaction (`agent_hub.audit.pieces`). Requests
refused before a principal is known and `429` answers are not audited here (module `agent_hub.http.pipeline`).
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow, DetailValue, StoredAudit, prepare, try_append_audits
from agent_hub.audit.generic_routes import GENERIC
from agent_hub.audit.placement import named_ids, piece, write_target
from agent_hub.audit.recorder import Recording, any_committed, deferred, unrecorded
from agent_hub.auth.keys import Principal
from agent_hub.db.pool import transaction
from agent_hub.errors import ERROR_STATUSES
from agent_hub.http.readlog import ReadLog

LOG = logging.getLogger("agent_hub.writelog")
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
UNAUDITED: Counter[str] = Counter()
"""`<METHOD> <route>` of every successful write outside GENERIC that left no row of its own (this process)."""


def write_result(status: int) -> str:
    """The audit result of a write answered with `status`."""
    if status < 400:
        return "ok"
    if status in (401, 403, 404):
        return "denied"
    return "failed" if status >= 500 else "rejected"


def error_code(status: int, body: bytes) -> str:
    """The error code of an answer (`ok` below 400; `unknown` when the body names no code of the closed list)."""
    if status < 400:
        return "ok"
    try:
        found = json.loads(body).get("error")
    except (ValueError, AttributeError):
        return "unknown"
    return found if isinstance(found, str) and found in ERROR_STATUSES else "unknown"


def guard_row(
    principal: Principal,
    *,
    method: str,
    route: str,
    status: int,
    code: str,
    path_params: Mapping[str, Any],
    query: Mapping[str, str],
    at: datetime,
) -> AuditRow:
    """The pipeline's own row of a write request (module docstring)."""
    ids = named_ids(path_params, query)
    kind, target_id = write_target(path_params)
    detail: dict[str, DetailValue] = {"method": method, "route": route[:256], "status": status, "code": code}
    position = piece(path_params) if status >= 400 else None
    if position is not None:
        detail["piece"] = position
    agent = principal.attributes.get("agent_id") if principal.kind == "agent" else None
    return AuditRow(
        at=at,
        actor_kind=principal.actor_kind,
        actor_id=principal.principal_id,
        action="request.write" if status < 400 else "request.refused",
        result=write_result(status),
        org_id=ids["org"],
        wg_id=ids["wg"],
        task_id=ids["task"],
        session_id=ids["session"],
        device_id=principal.principal_id if principal.kind == "device" else None,
        target_kind=kind,
        target_id=target_id,
        detail=detail,
        agent_id=agent if isinstance(agent, UUID) else None,
    )


def append_first(
    connection: psycopg.Connection[Any], log: ReadLog, row: AuditRow
) -> StoredAudit | readwait.Waiting | None:
    """Record `row` (`guard_row` of the request being processed, whose route is one of `readwait.ROUTES`, takes no query
    and names no ID) at the end of the route's transaction, when it is the first of its key: appended to the chain, or
    stored to wait for its place while another transaction holds the audit lock, so the route never waits for that lock
    here. The caller passes the result to `ReadLog.opened` after the commit. None, with nothing written, when the
    request's audit is a row of its own and when the key's window is open (`settle` counts the request in it)."""
    if not readwait.deferrable_write(row):
        raise ValueError(f"append_first records the rows of readwait.ROUTES, not of {row.detail.get('route')}")
    if not unrecorded() or log.repeat_window(row) is not None:
        return None
    appended = try_append_audits(connection, [row])
    if appended is not None:
        return appended[0]
    prepared = prepare(row)  # in the request's context: its acting agent (`chain.ACTING_AGENT`)
    waiting = readwait.Waiting(readwait.store(connection, prepared), prepared)
    deferred()  # the row is committed with the route's transaction: `settle` adds and counts nothing
    return waiting


def _recorded(pool: ConnectionPool[psycopg.Connection[Any]], recorded: Recording, status: int) -> bool:
    """The request's committed rows record its outcome (any row for a success, a row that is not `ok` for a
    refusal). A deferred success needs no read, and a request that noted no such row none either - neither opens a
    transaction (ADR-1191: no empty `BEGIN` and `COMMIT` per write request); otherwise one probe of the newest such row
    by the primary key, and a read of the others only when that row is not stored (`any_committed`)."""
    if status < 400 and recorded.deferred:
        return True
    rows = recorded.rows if status < 400 else [row for row in recorded.rows if row.result != "ok"]
    if not rows:
        return False
    with transaction(pool) as connection:
        return any_committed(connection, rows)


def settle(
    pool: ConnectionPool[psycopg.Connection[Any]],
    log: ReadLog,
    recorded: Recording,
    row: AuditRow,
    *,
    status: int,
    query: str,
) -> bool:
    """Write `row` (of a request answered with `status`, whose query has the fingerprint `query`) through the windowed
    log unless the request's committed rows record its outcome; True when it was written or counted."""
    if _recorded(pool, recorded, status):
        return False
    if status < 400 and not recorded.unchanged:
        method, route = str(row.detail["method"]), str(row.detail["route"])
        if (method, route) not in GENERIC:
            UNAUDITED[f"{method} {route}"] += 1
            LOG.error("audit: the successful write %s %s left no audit row of its own", method, route)
    log.admit(row, query)
    return True
