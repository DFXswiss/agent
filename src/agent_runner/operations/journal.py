"""Journal handler `operation.request` (`<area>/journal.py:HANDLERS`, ADR-027 section 4; 03-api.md sections 7.2 and
8.1; 05-runner.md section 12 step 2; contract change GST-07).

The guest journals every `request_operation` call as `operation.request {pending_id, operation_id, type, params,
idempotency_key?, requested_at, local_check?, local_error?}`. The handler runs inside the journal page's transaction
(`sessions.consume`): for a session that runs on this VM it records the operation in state `received`
(`records.insert`, idempotent on the operation ID, so a re-read page records nothing twice) with the acting user of
the session's turn at this point of the journal (`credentials.acting.stamp`, HOT-14) - for a request of a monitor's
check through its door (`origin: "monitor"`, ADR-940 section 3) the person who chose the mode (`acting_user`) - and
sends `NOTIFY
runner_operation`, which reaches the pipeline's listener after the commit. Everything else - checks, registration,
execution, the answer - happens in the pipeline, never in the journal transaction.

An operation of a session whose task's gate a cut decision closed, that leaves with a released main session, or that
is itself or whose main session was released or cut here and is stored `stopping` (its mark, kept over a restart of
the daemon; ADR-631, `sessions.moving.session_moving`), is remembered as refused when it is recorded; the pipeline
ends it without registering it. A session stopping for any other reason is handled as before.

`local_check:"rejected"` is binding: the guest already answered `rejected` with its `local_error`, so the runner
registers the operation as rejected with that error and never executes it. A rejection without a well-formed error
is recorded as `params_invalid`. The error keeps the guest's message and the pointers the contract allows
(`failures.contract_pointers`), so the result event names the reason as the session's answer did.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from psycopg import AsyncConnection

from agent_runner.credentials import acting
from agent_runner.guestlink.client import JournalRecord
from agent_runner.operations import failures, records
from agent_runner.operations.extensions import known_code, message_text
from agent_runner.sessions.journal import JournalRecordInvalid
from agent_runner.sessions.moving import moves_of, session_moving

CHANNEL = "runner_operation"
KIND = "operation.request"
KEYS = frozenset(
    {
        "pending_id",
        "operation_id",
        "type",
        "params",
        "idempotency_key",
        "requested_at",
        "local_check",
        "local_error",
        "origin",
    }
)
MONITOR = "monitor"
"""`origin` of a request of a monitor's check through its door (ADR-940 section 3; set only by the guest's control
process): its acting user is the person who chose the mode `monitor` for the task, not the user of the session's turn
(`acting_user`)."""
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_CODE_RE = re.compile(r"^[a-z][a-z_]{0,63}$")
_TIME_RE = re.compile(r"^[0-9T:.Z-]{1,40}$")
_UNSTORABLE_RE = re.compile("[\\x00\\ud800-\\udfff]")
MAX_DEPTH = 64


def storable(value: object, depth: int = 0) -> bool:
    """No NUL character or lone surrogate anywhere (PostgreSQL `jsonb` refuses them; a refused record must not stall
    the VM's journal) and a bounded nesting depth."""
    if depth > MAX_DEPTH:
        return False
    if isinstance(value, str):
        return _UNSTORABLE_RE.search(value) is None
    if isinstance(value, dict):
        return all(storable(k, depth + 1) and storable(v, depth + 1) for k, v in value.items())
    if isinstance(value, list):
        return all(storable(item, depth + 1) for item in value)
    return True


def _uuid(body: Mapping[str, Any], name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not _UUID_RE.fullmatch(value):
        raise JournalRecordInvalid(KIND)
    return value


def local_error(body: Mapping[str, Any]) -> dict[str, Any] | None:
    """The guest's binding error of a `local_check:"rejected"` request, None for a request that passed."""
    check = body.get("local_check", "passed")
    if check not in ("passed", "rejected"):
        raise JournalRecordInvalid(KIND)
    if check == "passed":
        return None
    error = body.get("local_error")
    code = error.get("code") if isinstance(error, dict) else None
    if not isinstance(code, str) or not _CODE_RE.fullmatch(code):
        return {"code": "params_invalid"}
    found: dict[str, Any] = {"code": known_code(code, "params_invalid")}
    assert isinstance(error, dict)
    # the guest's sentence goes on into the result event (`agent-platform task operations`), as the contract allows it
    message = message_text(error.get("message"))
    if message is not None:
        found["message"] = message
    found.update(failures.contract_pointers(error.get("pointers")))
    return found


def parse(body: Mapping[str, Any]) -> dict[str, Any]:
    """The checked fields of an `operation.request` body (`JournalRecordInvalid` for a malformed one)."""
    op_type, params, requested_at = body.get("type"), body.get("params"), body.get("requested_at")
    key = body.get("idempotency_key")
    valid = (
        set(body) <= KEYS
        and isinstance(op_type, str)
        and 1 <= len(op_type) <= 128
        and isinstance(params, dict)
        and isinstance(requested_at, str)
        and _TIME_RE.fullmatch(requested_at) is not None
        and (key is None or (isinstance(key, str) and 1 <= len(key) <= 128))
        and body.get("origin", MONITOR) == MONITOR
        and storable(dict(body))
    )
    if not valid:
        raise JournalRecordInvalid(KIND)
    return {
        "pending_id": _uuid(body, "pending_id"),
        "operation_id": _uuid(body, "operation_id"),
        "op_type": op_type,
        "params": params,
        "requested_at": requested_at,
        "idempotency_key": key,
        "local_error": local_error(body),
    }


async def acting_user(
    context: Any, conn: AsyncConnection[Any], session: Any, origin: object
) -> tuple[str | None, bool]:
    """The acting user of the request and whether its turn was typed: for a request of a monitor's door the person
    who chose the mode `monitor` (`runner.task_mode`, the hub's section `task_modes`) while that person still writes in
    the workgroup (`acting.still_acting`; else nobody), never a typed turn; otherwise the user of the session's turn
    (`acting.stamp`, `acting.typed_turn`)."""
    if origin != MONITOR:
        return await acting.stamp(conn, session), await acting.typed_turn(conn, session.id)
    cursor = await conn.execute(
        "SELECT chosen_by::text FROM runner.task_mode WHERE task_id = %s AND mode = %s", (session.task_id, MONITOR)
    )
    found = await cursor.fetchone()
    chooser = None if found is None else str(found[0])
    return await acting.still_acting(context, conn, session.id, chooser), False


async def operation_request(journal: Any, conn: AsyncConnection[Any], record: JournalRecord) -> None:
    session = await journal.session(conn, record)
    if session is None:
        return
    fields = parse(record.body)
    actor, typed = await acting_user(journal.env.context, conn, session, record.body.get("origin"))
    moves = moves_of(journal.env.context)
    if moves.closed(session.task_id, session.id) or await session_moving(conn, session.id):
        # the task moves (ADR-631): the pipeline ends it unregistered with `moving.MOVING`, a cut does not count it
        moves.refuse(fields["operation_id"])
    stored = await records.insert(
        conn,
        session_id=session.id,
        task_id=session.task_id,
        wg_id=session.wg_id,
        org_id=session.org_id,
        vm_id=journal.vm.id,
        actor_id=actor,
        actor_typed=typed,
        **fields,
    )
    if stored:
        await conn.execute("SELECT pg_notify(%s, '')", (CHANNEL,))


HANDLERS: dict[str, Callable[..., Any]] = {KIND: operation_request}
