"""Results of original operations for duplicates (03-api.md section 9 "Result delivery", section 10
`operation.result`; 05-runner.md section 12 step 6).

- `keep(...)`: the inbox hands every verified `operation.result` event (any device of the workgroup; E1-E5 with the
  author device assigned to the workgroup at `lh`) to this store. The header's `ref` must name the operation of the
  body and the body must be a final result (`succeeded` with `result`, or `failed`/`rejected`/`denied`/`expired` with
  an `error`), else it is refused (`result_invalid`). Every such event is kept, keyed by its event ID (migration
  `0072_operation_result_per_event`): a result another device of the workgroup forged first for an operation never
  withholds the one its author or the hub attests (`attested_outcome`, `original_outcome` with `author`). Where no
  author or event is named, the first one received counts.
- `original_outcome(conn, storage_key, operation_id, wg_id=..., op_type=...)`: the final outcome of an operation of
  the same workgroup from the local row when it ran on this device (same type; `succeeded`/`failed`), else from its
  stored `operation.result` event of that workgroup (opened into memory); None while neither is final or known.
- `task_commits(...)` / `own_commits(...)`: the commits a task created on any device of its workgroup - this device's
  rows, and the results of the operations the hub registered for the task on another device (a session that moved
  devices), opened from the same stored events (`github.push`, `github.rebase`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from agent_runner.operations import records
from agent_runner.operations.stored import open_stored
from agent_runner.orgs.db import session as store_session
from agent_runner.queries import device_api

INVALID = "result_invalid"
ERROR_STATUSES = frozenset({"failed", "rejected", "denied", "expired"})
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_CODE_RE = re.compile(r"^[a-z][a-z_]{0,63}$")


@dataclass(frozen=True)
class Outcome:
    status: str
    """`succeeded`, or the error status of the original (`failed`, `rejected`, `denied`, `expired`)."""
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


def outcome_of(body: Mapping[str, Any]) -> Outcome | None:
    """The outcome of an `operation.result` body, None when it is not a well-formed final result."""
    status, result, error = body.get("status"), body.get("result"), body.get("error")
    connection = body.get("connection_of")
    if "connection_of" in body and not (isinstance(connection, str) and _UUID_RE.fullmatch(connection)):
        return None
    keys = set(body) - {"connection_of"}
    if status == "succeeded" and isinstance(result, dict) and keys == {"operation_id", "status", "result"}:
        return Outcome("succeeded", result=result)
    well_formed = isinstance(error, dict) and isinstance(error.get("code"), str) and _CODE_RE.fullmatch(error["code"])
    if status in ERROR_STATUSES and well_formed and keys == {"operation_id", "status", "error"}:
        assert isinstance(error, dict)
        return Outcome(str(status), error=error)
    return None


def valid(header: Mapping[str, object], body: Mapping[str, Any]) -> bool:
    ref = header.get("ref")
    return (
        isinstance(ref, str)
        and _UUID_RE.fullmatch(ref) is not None
        and body.get("operation_id") == ref
        and outcome_of(body) is not None
    )


async def keep(
    conn: AsyncConnection[Any],
    *,
    operation_id: str,
    event_id: str,
    org_id: str,
    wg_id: str,
    author_sig: str,
    sealed: Mapping[str, object],
) -> bool:
    cur = await conn.execute(
        "INSERT INTO runner.operation_result (operation_id, event_id, org_id, wg_id, author_sig, sealed)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (operation_id, event_id, org_id, wg_id, author_sig, Jsonb(dict(sealed))),
    )
    return cur.rowcount == 1


def _local(row: records.Operation) -> Outcome | None:
    if row.state == "succeeded" and row.result is not None:
        return Outcome("succeeded", result=row.result)
    if row.state == "failed" and row.error_code is not None:
        error: dict[str, Any] = {"code": row.error_code}
        if row.retryable is not None:
            error["retryable"] = row.retryable
        return Outcome("failed", error=error)
    return None


async def original_outcome(
    conn: AsyncConnection[Any],
    storage_key: bytes,
    operation_id: str,
    *,
    wg_id: str,
    op_type: str,
    author: str | None = None,
) -> Outcome | None:
    """Only an original of the same workgroup counts (a guest receives plaintext of its own workgroup only, 00 §3
    B4), and a local original only of the same type; anything else the hub names is ignored. With `author` only an
    event that device signed counts (a `test.run` handed to it, ADR-631 section 8: no other device of the workgroup
    can answer for it)."""
    row = await records.get(conn, operation_id)
    if row is not None and (row.wg_id != wg_id or row.type != op_type):
        return None
    if row is not None:
        found = _local(row)
        if found is not None:
            return found
    # the first event received for the operation, or with `author` the first one that device signed: a result of
    # another device kept before it does not hide it
    cur = await conn.execute(
        "SELECT wg_id::text, author_sig, sealed FROM runner.operation_result WHERE operation_id = %s AND wg_id = %s"
        " AND (%s::text IS NULL OR sealed->'header'->>'author' = %s) ORDER BY received_at, event_id LIMIT 1",
        (operation_id, wg_id, author, author),
    )
    stored = await cur.fetchone()
    if stored is None:
        return None
    header = stored[2].get("header") if isinstance(stored[2], dict) else None
    if author is not None and (not isinstance(header, dict) or header.get("author") != author):
        return None
    body = await open_stored(conn, storage_key, str(stored[0]), stored[2], str(stored[1]))
    return None if body is None else outcome_of(body)


async def attested_outcome(
    conn: AsyncConnection[Any],
    storage_key: bytes,
    event_id: str,
    *,
    operation_id: str,
    wg_id: str,
    author: str | None,
) -> Outcome | None:
    """The outcome of exactly the `operation.result` event the hub attested for an operation (`result_event_id`), when
    this device keeps it: of the workgroup, signed by `author` (the device a run was handed to, ADR-631 section 8),
    for that operation. None while it has not arrived."""
    cur = await conn.execute(
        "SELECT wg_id::text, author_sig, sealed FROM runner.operation_result WHERE event_id = %s AND wg_id = %s"
        " AND operation_id = %s",
        (event_id, wg_id, operation_id),
    )
    stored = await cur.fetchone()
    header = None if stored is None or not isinstance(stored[2], dict) else stored[2].get("header")
    if stored is None or not isinstance(header, dict) or header.get("author") != author:
        return None
    body = await open_stored(conn, storage_key, str(stored[0]), stored[2], str(stored[1]))
    return None if body is None else outcome_of(body)


async def task_commits(
    conn: AsyncConnection[Any],
    task_id: str,
    *,
    wg_id: str,
    storage_key: bytes,
    attested: Sequence[records.Attested] = (),
) -> set[str]:
    """Commit SHAs the task created, on whichever device of its workgroup it ran (`github.push`, `github.rebase`;
    `records.created_commit` of its succeeded `github.commit` and `github.rebase` operations).

    Those of this device come from its rows (`records.task_commits`). Those of another device - a session that moved
    devices made its commits there - come from `attested`, the hub's registration: the hub accepts an operation only
    from the device its session runs on and a `result_event_id` only when it names that device's own `operation.result`
    of that operation (`agent_hub.outbox.handlers_operation`). The result itself is the verified event this device
    keeps (`runner.operation_result`, every device of the workgroup, `keep`): exactly the attested event, opened again
    with its signature, and its signed header must name the task, its body the operation, in the task's workgroup.
    Nothing else attributes a commit: a device of the workgroup cannot attribute one by sending events alone."""
    found = await records.task_commits(conn, task_id)
    # each attested pair of operation and result event, with the type the hub named for it
    pairs = {
        (item.operation_id, item.result_event_id): item.type
        for item in attested
        if item.type in records.TASK_COMMIT_TYPES
    }
    cur = await conn.execute(
        "SELECT operation_id::text, event_id::text, author_sig, sealed FROM runner.operation_result"
        " WHERE event_id = ANY(%s::uuid[]) AND wg_id = %s AND sealed->'header'->>'task' = %s",
        ([event for _operation, event in pairs], wg_id, str(task_id)),
    )
    for operation_id, event_id, author_sig, sealed in await cur.fetchall():
        op_type = pairs.get((operation_id, event_id))
        if op_type is None:  # the event of another attested operation: exactly the attested pair counts
            continue
        body = await open_stored(conn, storage_key, wg_id, sealed, str(author_sig))
        outcome = None if body is None or body.get("operation_id") != operation_id else outcome_of(body)
        result = None if outcome is None else outcome.result
        # the signed result must show the type the hub named: its exact shape (`records.shaped`)
        typed = result is not None and records.shaped(op_type, result)
        sha = records.created_commit(op_type, result) if typed and result is not None else None
        if sha is not None:
            found.add(sha)
    return found


async def own_commits(
    context: Any, pool: Any, task_id: str, *, wg_id: str, storage_key: bytes, needed: str | None = None
) -> set[str]:
    """The commits of the task (`task_commits`, store `pool`): this device's rows first; the hub's registration of the
    task's operations (`queries.device_api.succeeded_operations`) is read only when `needed` is not among them (`None`:
    always), so a session that never moved costs no hub read. A hub that does not answer leaves this device's rows
    (fail closed)."""
    async with store_session(pool) as conn:
        found = await records.task_commits(conn, task_id)
    if needed is not None and needed in found:
        return found
    attested = await device_api.succeeded_operations(context, task_id, records.TASK_COMMIT_TYPES)
    async with store_session(pool) as conn:
        return await task_commits(conn, task_id, wg_id=wg_id, storage_key=storage_key, attested=attested)
