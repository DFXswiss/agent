"""Task metadata from the hub's device endpoints (03-api.md section 6.1): `GET /v1/device/workgroups/{wg}/tasks` and
`GET /v1/device/tasks/{task}` (right `device:wg`).

The answers are verified against the pinned hub key by the hub client. The hub sees task metadata in plaintext (state,
owner, times; 04-crypto.md section 7) but titles only as `task.meta` events, so the reads take the titles from the
verified events (`sessions.profiles`). A hub answer is still only metadata of a party that must not widen the read
scope: every row of a task list must belong to the session's org and the listed workgroup, a single task must belong
to the session's org and to a workgroup the session may read (`ReadScope.readable`, ADR-089; any other is `not_found`
"There is no such task you can read.", whatever the reason), and rows or fields that do not have the form of the
contract are dropped (lists) or make the read `unavailable` (a single task). A refusal `403`/`404` is "no such task"
(`None`); an unreachable hub or any other refusal is `unavailable`. The hub names the workgroup of a task, but the
reads take content only from events sealed in that workgroup's scope, so a hub that names a wrong workgroup yields no
content of another one.

KOR-52 (ADR-095 section 1): a task row may carry its `number` and a session row its `agent_path`, the handles of the
main agent and its subagents. A hub of an older release sends neither (`number` None, no path); a value that breaks the
contract drops the row like any other field (a path must also have one ordinal per level of the session's depth).

ADR-4759: a task row names its state in `task_state` (`pending`, `unknown` among them), which the reads return, and a
session row what it does in `meaning`; a hub of an older release sends neither. A guest without `guest_features.WAITS`
refuses an answer with one of them, so its reads name the state `older_state` and no `meaning` (`common.knows_waits`).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlencode

from agent_runner.operations.records import Attested
from agent_runner.queries.rights import ReadRefused, ReadScope
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TASK_STATES = frozenset({"scheduling", "starting", "working", "pending", "unknown", "idle", "failed", "closed"})
SESSION_STATES = frozenset(
    {
        "requested",
        "vm_assigning",
        "vm_ready",
        "sandbox_ready",
        "agent_starting",
        "prompt_delivering",
        "working",
        "idle",
        "suspended",
        "resuming",
        "stopping",
        "stopped",
        "failed",
    }
)
WAITING_STATES = frozenset({"pending", "unknown"})
"""The task states a guest without `guest_features.WAITS` does not know."""
MEANINGS = frozenset({"work", "wait", "rest", "end", "unknown"})
WAIT_CAUSES = frozenset(
    {
        "queued",
        "starting",
        "operation",
        "test_vm",
        "work_vm",
        "github_wait",
        "checks",
        "mail",
        "host",
        "subagent",
        "model_retry",
        "quota_wait",
        "urgency_hold",
        "device",
        "confirmation",
        "device_silent",
        "test_unreported",
    }
)
"""`common.json#/$defs/wait_cause`."""
OPERATION_STATES = frozenset(
    {"received", "rejected", "accepted", "duplicate", "denied", "executing", "succeeded", "failed", "expired"}
)
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TIME_RE = re.compile(
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$"
)
OPERATION_TYPE_RE = re.compile(r"^(?=.{1,64}$)[a-z][a-z_]*(\.[a-z][a-z_]*)+$")
BEFORE_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
AGENT_PATH_RE = re.compile(r"^[1-9][0-9]{0,8}(\.[1-9][0-9]{0,8})*$")
NUMBER_MAX = 9007199254740991
MAX_SESSIONS, MAX_OPERATIONS = 100, 1000
"""The maxima of `api/device-task-get.response.json` (a hub answering more is cut to them)."""
HUB_UNAVAILABLE = ReadRefused("unavailable", "The platform is not reachable right now. Try again later.")
HUB_INVALID = ReadRefused("unavailable", "The platform answered with invalid task data.")
TASK_NOT_FOUND = ReadRefused("not_found", "There is no such task you can read.")


@dataclass(frozen=True)
class TaskRow:
    task_id: str
    wg_id: str
    owner_id: str
    state: str
    created_at: str
    last_activity_at: str
    number: int | None = None
    """The task's number in its organization (`#<number>`), None from a hub that does not send it."""


def _uuid(value: object) -> bool:
    return isinstance(value, str) and UUID_RE.fullmatch(value) is not None


def _time(value: object) -> bool:
    return isinstance(value, str) and TIME_RE.fullmatch(value) is not None


def older_state(state: str) -> str:
    """A task state in the form a guest without `guest_features.WAITS` knows: a task that waits or whose device is
    silent is `scheduling`, as the hub names it to a runner of an earlier version."""
    return "scheduling" if state in WAITING_STATES else state


def meaning(value: object) -> dict[str, str | None] | None:
    """What a session does (`common.json#/$defs/session_meaning`) in the contract's form, None for anything else: a
    hub of an older release sends none, and a kind or cause this runner does not know is left out, never guessed."""
    if not isinstance(value, Mapping):
        return None
    kind, cause, since = value.get("kind"), value.get("cause"), value.get("since")
    if not isinstance(kind, str) or kind not in MEANINGS:
        return None
    if cause is not None and (not isinstance(cause, str) or cause not in WAIT_CAUSES):
        return None
    return {"kind": kind, "cause": cause, "since": since} if since is None or _time(since) else None


def without_meaning(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows of sessions in the form a guest without `guest_features.WAITS` accepts."""
    return [{key: value for key, value in row.items() if key != "meaning"} for row in rows]


def _number(value: Mapping[str, Any]) -> tuple[bool, int | None]:
    """`(valid, number)` of a task row: absent or null is valid and None."""
    number = value.get("number")
    if number is None:
        return True, None
    return type(number) is int and 1 <= number <= NUMBER_MAX, number


def task_row(scope: ReadScope, value: object, wg_id: str) -> TaskRow | None:
    """A task row of the session's org and workgroup `wg_id` with the fields the reads return, else None."""
    if not isinstance(value, Mapping):
        return None
    number_valid, number = _number(value)
    valid = (
        number_valid
        and _uuid(value.get("task_id"))
        and value.get("org_id") == scope.org_id
        and value.get("wg_id") == wg_id
        and _uuid(value.get("owner_id"))
        and value.get("state") in TASK_STATES
        and _time(value.get("created_at"))
        and _time(value.get("last_activity_at"))
    )
    if not valid:
        return None
    return TaskRow(
        task_id=value["task_id"],
        wg_id=wg_id,
        owner_id=value["owner_id"],
        # the state itself (ADR-4759): `state` says `scheduling` for one a runner of an earlier version does not know
        state=value["task_state"] if value.get("task_state") in TASK_STATES else value["state"],
        created_at=value["created_at"],
        last_activity_at=value["last_activity_at"],
        number=number,
    )


async def _get(context: Any, target: str) -> dict[str, object] | None:
    sync = runtime(context)
    if sync is None:
        raise HUB_UNAVAILABLE
    try:
        return await sync.client.request("GET", target)
    except HubRefusal as exc:
        if exc.status in (403, 404):
            return None
        raise HUB_UNAVAILABLE from None
    except HubTransportError:
        raise HUB_UNAVAILABLE from None


async def session_models(context: Any, task_id: str) -> dict[str, str]:
    """Session ID -> `model_id` of every subagent session (depth >= 1) of the session's own task `task_id`, as the
    hub's `GET /v1/device/tasks/{task}` names it (`session_row.model_id`, the model the session runs or ran with; a
    session without one is left out). For the model of an A38 review record (KONZEPT E-80, `github.a38_models`): no
    read scope is applied, the caller reads only its own task. `HUB_UNAVAILABLE` when the hub cannot be asked,
    `HUB_INVALID` for an answer without the task or a session list (fail closed: the caller refuses)."""
    answer = await _get(context, f"/v1/device/tasks/{quote(task_id)}")
    raw = None if answer is None else answer.get("task")
    sessions = None if answer is None else answer.get("sessions")
    if not isinstance(raw, Mapping) or raw.get("task_id") != task_id or not isinstance(sessions, list):
        raise HUB_INVALID
    found: dict[str, str] = {}
    for row in sessions:  # every row: the hub lists the oldest first, so a cut would drop the newest subagents
        if not isinstance(row, Mapping):
            continue
        session_id, depth, model = row.get("session_id"), row.get("depth"), row.get("model_id")
        if _uuid(session_id) and type(depth) is int and depth >= 1 and isinstance(model, str) and model:
            found[str(session_id)] = model
    return found


async def tasks(
    context: Any, scope: ReadScope, wg_id: str, *, state: str | None, before: str | None, limit: int | None
) -> tuple[list[TaskRow], str | None]:
    """One page of the tasks of workgroup `wg_id` (the caller checked that the session may read it), newest first,
    and the hub's `next_before`."""
    pairs = (("state", state), ("before", before), ("limit", limit))
    query = {name: str(value) for name, value in pairs if value is not None}
    target = f"/v1/device/workgroups/{quote(wg_id)}/tasks"
    answer = await _get(context, target + (f"?{urlencode(query)}" if query else ""))
    if answer is None:
        return [], None
    listed = answer.get("tasks")
    found = (task_row(scope, item, wg_id) for item in (listed if isinstance(listed, list) else []))
    rows = [row for row in found if row]
    following = answer.get("next_before")
    if limit is not None and len(rows) > limit:
        # a hub answering more rows than asked: the rest is not reachable through its cursor, so none is given
        return rows[:limit], None
    return rows, following if isinstance(following, str) and BEFORE_RE.fullmatch(following) else None


@dataclass(frozen=True)
class TaskDetail:
    task: TaskRow
    sessions: list[dict[str, Any]]
    operations: list[dict[str, Any]]
    agent_paths: dict[str, str] = field(default_factory=dict)
    """Session ID -> `agent_path` of the subagent sessions whose row carries one."""


def _path_fits(path: object, depth: int) -> bool:
    """An absent path fits every session (older hub); a present one is a subagent's, one ordinal per level."""
    if path is None:
        return True
    return isinstance(path, str) and AGENT_PATH_RE.fullmatch(path) is not None and path.count(".") + 1 == depth


def _session(value: object) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    depth, parent = value.get("depth"), value.get("parent_session_id")
    valid = (
        _uuid(value.get("session_id"))
        and value.get("state") in SESSION_STATES
        and type(depth) is int
        and depth >= 0
        and (parent is None or _uuid(parent))
        and _path_fits(value.get("agent_path"), depth)
    )
    if not valid:
        return None
    row = {"id": value["session_id"], "state": value["state"], "depth": depth, "parent_session_id": parent}
    does = meaning(value.get("meaning"))
    return row if does is None else {**row, "meaning": does}


def _operation(value: object) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    op_type = value.get("type")
    valid = (
        _uuid(value.get("id"))
        and isinstance(op_type, str)
        and OPERATION_TYPE_RE.fullmatch(op_type) is not None
        and value.get("state") in OPERATION_STATES
    )
    return {"id": value["id"], "type": op_type, "state": value["state"]} if valid else None


async def task(context: Any, scope: ReadScope, task_id: str) -> TaskDetail | None:
    """The task with its sessions and operations; None when the hub knows no such task (module docstring)."""
    answer = await _get(context, f"/v1/device/tasks/{quote(task_id)}")
    if answer is None:
        return None
    raw = answer.get("task")
    wg_id = raw.get("wg_id") if isinstance(raw, Mapping) else None
    if not isinstance(wg_id, str):
        raise HUB_INVALID
    if wg_id != scope.wg_id:
        try:
            scope.readable(wg_id)
        except ReadRefused:
            # a task of a workgroup the session may not read (or this device cannot): the same answer as no task
            raise TASK_NOT_FOUND.at(wg_id) if wg_id in scope.state.workgroups else TASK_NOT_FOUND from None
    found = task_row(scope, raw, wg_id)
    if found is None or found.task_id != task_id:
        raise HUB_INVALID
    sessions, operations = answer.get("sessions"), answer.get("operations")
    rows = sessions if isinstance(sessions, list) else []
    kept = [(row, found_session) for row in rows if (found_session := _session(row)) is not None][:MAX_SESSIONS]
    return TaskDetail(
        task=found,
        sessions=[found_session for _row, found_session in kept],
        agent_paths={
            found_session["id"]: row["agent_path"]
            for row, found_session in kept
            if isinstance(row.get("agent_path"), str)
        },
        operations=[o for o in map(_operation, operations if isinstance(operations, list) else []) if o is not None][
            :MAX_OPERATIONS
        ],
    )


@dataclass(frozen=True)
class Registered:
    """An operation of a task as the hub registered it, in any state (`registered`)."""

    operation_id: str
    type: str
    state: str
    error_code: str | None
    result_event_id: str | None


async def registered(context: Any, task_id: str, wg_id: str, operation_id: str) -> Registered | None:
    """The operation of the session's own task as the hub registered it; None when the hub knows no such operation of
    the task in the workgroup. `HUB_UNAVAILABLE` when the hub cannot be asked, `HUB_INVALID` for an answer without the
    task or its operations. Like `task_operations` it reads only the task of the requesting session."""
    answer = await _get(context, f"/v1/device/tasks/{quote(task_id)}")
    if answer is None:
        return None
    raw, operations = answer.get("task"), answer.get("operations")
    if not isinstance(raw, Mapping) or raw.get("task_id") != task_id or not isinstance(operations, list):
        raise HUB_INVALID
    if raw.get("wg_id") != wg_id:
        return None
    for value in operations:
        row = _operation(value)
        if row is None or row["id"] != operation_id:
            continue
        code, event = value.get("error_code"), value.get("result_event_id")
        return Registered(
            operation_id=operation_id,
            type=row["type"],
            state=row["state"],
            error_code=code if isinstance(code, str) else None,
            result_event_id=str(event) if _uuid(event) else None,
        )
    return None


async def succeeded_operations(context: Any, task_id: str, types: Collection[str]) -> list[Attested]:
    """The task's succeeded operations of `types` with their result event, as the hub registered them (the same
    `GET /v1/device/tasks/{task}`; `results.task_commits` uses them to attribute the commits a session made on another
    device, `results.task_pulls` the pull requests). Not a read of a session: no read scope applies, and nothing of
    it reaches a session. Fail closed - an unreachable hub, a refusal, a task with another ID or a row without the
    contract's form yield nothing (`task_operations` None), so the attribution falls back to this device's own
    operations."""
    found = await task_operations(context, task_id, types) or []
    # filtered first, then cut: oldest first, so the cut keeps the newest, which name the current head
    return found[-MAX_OPERATIONS:]


async def task_operations(context: Any, task_id: str, types: Collection[str]) -> list[Attested] | None:
    """The task's succeeded operations of `types` with their result event, every one the hub lists, oldest first, with
    None where the hub could not be read - unreachable, a refusal, a task with another ID or an answer without the
    operations - so a caller that lists what it read tells a gap from none and cuts the list itself
    (`results.task_verdicts`: `github.list_reviews` answers `truncated` then). The caller names only the task of the
    requesting session, so no read scope applies: what reaches a session is at most the verdicts of its own task for
    the pull request it asked for, which every reach of `github.list_reviews` covers."""
    try:
        answer = await _get(context, f"/v1/device/tasks/{quote(task_id)}")
    except ReadRefused:
        return None
    raw = None if answer is None else answer.get("task")
    operations = None if answer is None else answer.get("operations")
    if not isinstance(raw, Mapping) or raw.get("task_id") != task_id or not isinstance(operations, list):
        return None
    found = []
    for value in operations:
        row = _operation(value)
        event = value.get("result_event_id") if row is not None and isinstance(value, Mapping) else None
        if row is not None and row["state"] == "succeeded" and row["type"] in types and _uuid(event):
            found.append(Attested(row["id"], row["type"], str(event)))
    return found
