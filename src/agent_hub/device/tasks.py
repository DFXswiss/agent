"""Task metadata for devices (03-api.md section 6.1): `GET /v1/device/workgroups/{wg}/tasks` and
`GET /v1/device/tasks/{task}`, read-only from the tables of the tasks area (02-data-model.md sections 2.4, 2.5).

Both need `device:wg`: the device is assigned to the workgroup (of the task); an unknown or foreign workgroup or task
is `404 not_found`. Rows carry metadata only - titles, prompts and output live in events.

- A task row is `{task_id, org_id, wg_id, owner_id, state, state_reason, created_at, state_at, last_activity_at,
  closed_at, main_session_id, title_event_id, number, name_event_id, pr_links, pr_open, agent_program}`;
  `main_session_id` is the
  task's current session of depth 0 (the newest one, as in the browser API; KOR-06 A-15), `title_event_id` the newest
  `task.meta` event of the task, `number` the task's number in its organization and `name_event_id` the newest
  `task.agent_name` event (null without one): the runner names a session's main agent and handle from them (ADR-095
  sections 1 and 3). Like every task row (`task_row` of contracts/api/objects.json) it carries `pr_links` and
  `pr_open`, the number of the task's linked pull requests and of those without an outcome
  (contracts/changes/PR-LINKS.md), and `agent_program`, the agent program the task runs, from the stored column
  `task.agent_program` (contracts/changes/TASK-AGENT-PROGRAM.md).
- `task_state` is the task's state (ADR-4759) and `waits` its waits. `state` is the same, except that it says
  `scheduling` without a reason for `pending` and `unknown`: a runner of before these states drops a row with a state it
  does not know, and an agent would no longer see the task. A newer runner reads `task_state`.
- The list is newest first (`created_at DESC, id DESC`, 02-data-model.md section 1 rule 5) with the optional filter
  `state` - `scheduling` names every row whose `state` says it, so also the `pending` and `unknown` tasks; a runner that
  reads `task_state` asks for these two by their own names -, at most `limit` rows (default 50, max 200) and the opaque
  cursor `next_before` (b64u of the canonical `{"at": <microseconds>, "id"}` of the last row); `before` continues after
  that row.
- The task answer adds its sessions (the tree: by depth, then creation; each with its `agent_path`) and its operations
  (`{id, type, state, error_code, result_event_id}`, oldest first); a device whose runner does not know
  `runner_outdated` reads the code of the same refusal before, by the operation's type (`params_invalid`, for a
  `github.merge` `rights_denied`; `agent_hub.compat.device_code`), from a column of the same statement.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import compat
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.sessions.derive import PENDING, UNKNOWN
from agent_hub.sessions.derive import TASK_STATES as _TASK_STATES
from agent_hub.sessions.work import served

Connection = psycopg.Connection[Any]
LIST_DEFAULT = 50
LIST_MAX = 200
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
TASK_STATES = frozenset(_TASK_STATES)
_TASK_COLUMNS = (
    "t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason, t.created_at, t.state_at, t.last_activity_at,"
    " t.closed_at,"
    " (SELECT s.id FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1),"
    " (SELECT e.id FROM hub.event e WHERE e.task_id = t.id AND e.scope_id = t.wg_id AND e.kind = 'task.meta'"
    " ORDER BY e.scope_seq DESC LIMIT 1),"
    " t.number,"
    " (SELECT e.id FROM hub.event e WHERE e.task_id = t.id AND e.scope_id = t.wg_id AND e.kind = 'task.agent_name'"
    " ORDER BY e.scope_seq DESC LIMIT 1),"
    " (SELECT count(*) FROM hub.pr_link l WHERE l.task_id = t.id),"
    " (SELECT count(*) FROM hub.pr_link l WHERE l.task_id = t.id AND l.outcome IS NULL),"
    " t.agent_program,"
    " t.waits"
)
_SESSION_COLUMNS = (
    "id, task_id, org_id, wg_id, owner_id, device_id, vm_id, parent_session_id, origin_operation_id, depth, state,"
    " state_reason, model_access, model_id, agent_kind, agent_version, estimate_ms, created_at, ready_at,"
    " first_working_at, ended_at, agent_path, meaning"
)
_SESSION_FIELDS = (
    "session_id",
    "task_id",
    "org_id",
    "wg_id",
    "owner_id",
    "device_id",
    "vm_id",
    "parent_session_id",
    "origin_operation_id",
    "depth",
    "state",
    "state_reason",
    "model_access",
    "model_id",
    "agent_kind",
    "agent_version",
    "estimate_ms",
    "created_at",
    "ready_at",
    "first_working_at",
    "ended_at",
    "agent_path",
    "meaning",
)


def _json(value: Any) -> Any:
    """A column value as JSON: UUIDs as text, times in the API form, the rest unchanged."""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return format_time(value)
    return value


def task_row(row: tuple[Any, ...]) -> dict[str, Any]:
    """A task row in the API form."""
    names = (
        "task_id",
        "org_id",
        "wg_id",
        "owner_id",
        "state",
        "state_reason",
        "created_at",
        "state_at",
        "last_activity_at",
        "closed_at",
        "main_session_id",
        "title_event_id",
        "number",
        "name_event_id",
        "pr_links",
        "pr_open",
        "agent_program",
        "waits",
    )
    found = {name: _json(value) for name, value in zip(names, row, strict=True)}
    found["task_state"] = found["state"]
    if found["state"] in NEW_STATES:
        found["state"], found["state_reason"] = OLD_STATE, None
    return found


NEW_STATES = frozenset({PENDING, UNKNOWN})
OLD_STATE = "scheduling"
"""What `state` says for a state of `NEW_STATES` (module docstring): the state a runner of before ADR-4759 knows for a
task that goes on by itself and does not work."""


def encode_cursor(at: datetime, task: UUID | str) -> str:
    """The opaque list cursor of a row (its creation time in microseconds since the epoch and its ID, as text with the
    mark of an order in front of it: `agent_hub.events.views.View.mark`)."""
    micros = (at - EPOCH) // timedelta(microseconds=1)
    return b64u_encode(canonical({"at": micros, "id": str(task)}))


CURSOR_MAX = 256
"""The longest text taken as a cursor: one the hub writes is about 80 characters."""


def decode_cursor(text: str) -> tuple[datetime, UUID]:
    """`(created_at, id)` of a cursor; anything else is `400 request_invalid` at `/before`. Its shape is checked
    before anything of it is used - an object of exactly `at` (an integer) and `id` (a text) -, so a cursor of any
    other JSON value is refused, never a failure."""
    try:
        if not isinstance(text, str) or len(text) > CURSOR_MAX:
            raise ValueError("not a cursor")
        data = json.loads(b64u_decode(text))
        if not isinstance(data, dict) or set(data) != {"at", "id"}:
            raise ValueError("not a cursor")
        micros, written = data["at"], data["id"]
        if not isinstance(micros, int) or isinstance(micros, bool) or not isinstance(written, str):
            raise ValueError("not a cursor")
        at = EPOCH + timedelta(microseconds=micros)
        task = UUID(written)
        if encode_cursor(at, task) != text:
            raise ValueError("not a cursor")
    except (CryptoError, ValueError, OverflowError):
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None
    return at, task


def list_tasks(
    connection: Connection,
    view: DeviceView,
    wg: UUID,
    *,
    state: str | None = None,
    before: str | None = None,
    limit: int = LIST_DEFAULT,
) -> dict[str, Any]:
    """The tasks of an assigned workgroup, newest first (module docstring)."""
    if not view.reads_wg(wg):
        raise HubError("not_found")
    clauses = ["t.wg_id = %s"]
    params: list[Any] = [wg]
    if state is not None:
        clauses.append("t.state = ANY(%s)")
        params.append([state, *sorted(NEW_STATES)] if state == OLD_STATE else [state])
    if before is not None:
        at, task = decode_cursor(before)
        clauses.append("(t.created_at, t.id) < (%s, %s)")
        params.extend([at, task])
    params.append(limit + 1)
    rows = connection.execute(
        f"SELECT {_TASK_COLUMNS} FROM hub.task t WHERE "
        + " AND ".join(clauses)
        + " ORDER BY t.created_at DESC, t.id DESC LIMIT %s",
        params,
    ).fetchall()
    page = rows[:limit]
    more = len(rows) > limit
    return {
        "tasks": [task_row(row) for row in page],
        "next_before": encode_cursor(page[-1][6], page[-1][0]) if more else None,
    }


_OPERATIONS = (
    "SELECT coalesce('[' || string_agg(row_to_json((SELECT r FROM (SELECT o.id, o.type, o.state,"
    " CASE WHEN o.error_code = %s AND NOT " + compat.KNOWS_COLUMN + " THEN coalesce(%s::jsonb ->> o.type, %s)"
    " ELSE o.error_code END AS error_code, o.result_event_id) r))::text, ',' ORDER BY o.created_at, o.id) || ']',"
    " '[]') FROM hub.operation o WHERE o.task_id = %s"
)
"""The operations of a task as one JSON text, oldest first, with `runner_outdated` in the form the reading device knows
(`agent_hub.compat.device_code`)."""


def _operations_params(device: object, task: UUID) -> tuple[object, ...]:
    others = json.dumps(compat.other_fallbacks())
    return (compat.CODE, *compat.knows_params(device), others, compat.FALLBACK, task)


def get_task(connection: Connection, view: DeviceView, task: UUID) -> bytes:
    """A task of an assigned workgroup with its sessions and operations, as the JSON text of the answer. The database
    writes the list of the operations (`_OPERATIONS`): a task has thousands of them, and every one made an object of
    its own in the one hub process, which every other request waited for (V54 of the hub call inventory)."""
    row = connection.execute(f"SELECT {_TASK_COLUMNS} FROM hub.task t WHERE t.id = %s", (task,)).fetchone()
    if row is None or not view.reads_wg(row[2]):
        raise HubError("not_found")
    sessions = [
        {name: _json(value) for name, value in zip(_SESSION_FIELDS, found, strict=True)}
        for found in connection.execute(
            f"SELECT {_SESSION_COLUMNS} FROM hub.session WHERE task_id = %s ORDER BY depth, created_at, id", (task,)
        )
    ]
    for session in sessions:
        session["meaning"] = served(session["state"], session["meaning"])
    operations = connection.execute(_OPERATIONS, _operations_params(view.device_id, task)).fetchone()
    assert operations is not None  # an aggregate without groups gives one row
    answer = {"task": task_row(row), "sessions": sessions}
    head = json.dumps(answer, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return f'{head[:-1]},"operations":{operations[0]}}}'.encode()
