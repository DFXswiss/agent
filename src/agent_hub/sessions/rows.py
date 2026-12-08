"""Reading task and session rows in their API form (contracts `api/objects.json`: `task_row`, `session_row`,
`session_transition`, `task_transition`, `usage`, `vm_row`).

Rows carry metadata only (02-data-model.md section 2.4): the title of a task lives in its `task.meta` events, prompts
and output in events. In a task row `main_session_id` is the **current** main session (the newest session of depth
0: a follow-up prompt after `stopped`/`failed` creates a new one, 03-api.md section 4.6.3) and `title_event_id` the
newest `task.meta` event of the task. A session row also names how a new main session continued the conversation
(`context_restore`: `restored` from the task's checkpoint, `fallback` with `context_reason` when it had to start a new
conversation, null while nothing was reported; ADR-072 section 7). `github_identity` is the GitHub identity chosen
for the session (ADR-078 section 3, null without a choice); `triggered_by` who triggered it (the author of the prompt
a main session was created for, the triggering person of a child session's `subagent.request`, null when unknown;
ADR-083 section 2). `interrupted_at` is set while the session's device has failed (ADR-087 section 2, null otherwise;
an ended session keeps it), `failover_of` names, for a session the hub started on another device after a device
failure, the lost session it continues (ADR-087 section 3); `recovery_of`, `recovery_cause` and `recovery_attempt`
name, for the hub's automatic next attempt after a failure the platform is responsible for, the failed session, its
failure reason and the number of the attempt (ADR-371). `agent_profile` is the rights profile snapshot of a task
(for its main sessions) or of a child started with a profile of its own (`{name, operations, reads}`, null without;
ADR-094 section 1): a child without one works with what its parent has. The handles of ADR-095 section 1 (KOR-52): a
task row names the task's `number` in its organization and `name_event_id`, the newest `task.agent_name` event of the
task (the main agent's name, null without one); a session row its `agent_path` (null for a main session).
`analysis` marks an analysis task with its scope and period (`{scope, since, until}`, null for every other task;
ADR-097 section 1). The ticket fields of ADR-107 (E-41): `status` (`todo`, `inProgress`, `completed`), `urgency`
(`low`, `normal`, `high`, `urgent`), `assignee_id` (the responsible user, null without one) and `topic_id` (the topic,
null without one); a captured task has no session, so its `main_session_id` is null. `modes` lists the working modes
that are on for a task (`task_mode`, by name; ADR-098 section 3) and is left out while none is on.
A closed task names who booked it as completed (`completed_by`: `user`, `system` or `agent`, HOT-53),
absent while it is open and for a task closed before the hub recorded it. `no_pr_at` is the "no PR" mark of a task
that changed a repository without a pull request (contracts/changes/DRAFT-PR.md): the earliest first change its
sessions reported (`session.draft_missing_since`) plus `NO_PR_AFTER`; the task list shows "No PR" from that time on.
It is left out while none is reported, for a closed task (the mark steers a task that is still open) and while the
task has a linked pull request that is open or merged (a `pr_link` whose `outcome` is not `closed`). The time needs
no write when it passes, so a session that stops writing before the limit is marked as well. `waiting_action` is the
step a person may take while the task waits for a place to run (`agent_hub.attention.derive.waiting_action`: `assign`
a device, or let the platform choose, `automatic`); it is left out for every other task. `pr_links` is the number of
pull requests linked to the task (`hub.pr_link`, a device's and a person's links) and `pr_open` the number of those
without an outcome (open, or nothing reported; `agent_hub.contexts.store`): a client shows a task's links from these
counts and the task's own list (`GET /v1/workgroups/{wg}/pr-links?task=`) and never filters the links of the whole
workgroup (contracts/changes/PR-LINKS.md, rule E-58 of the concept, `KONZEPT.md#e-58`).
`cut` (ADR-631 section 6 step 4): with `failover_of`, it names a session whose turn was cut on a device short of room,
so this session repeats it after a move, not after a device failure.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.attention.derive import waiting_action
from agent_hub.crypto.encoding import format_time
from agent_hub.sessions.derive import failover_cut_sql

Connection = psycopg.Connection[Any]
NO_PR_AFTER = timedelta(minutes=10)
"""How long after its first change of a repository a task without a pull request is shown as "no PR" (DRAFT-PR). The
guest gives the instruction to open the draft with that first change; branch, signed initial commit, push and draft
are four operations of a minute or two, so a session that follows it is never marked, and ten minutes still mark a
task long before the 30 to 60 minutes of code without a pull request observed on 2026-12-02
(`agent_guest.draftpr.FLAG_MINUTES` names the same minutes in the instruction)."""
TASK_FIELDS = (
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
    "github_identity",
    "agent_profile",
    "number",
    "name_event_id",
    "analysis",
    "status",
    "urgency",
    "assignee_id",
    "topic_id",
)
TASK_COLUMNS = (
    "t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason, t.created_at, t.state_at, t.last_activity_at,"
    " t.closed_at,"
    " (SELECT s.id FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC"
    " LIMIT 1),"
    " (SELECT e.id FROM hub.event e WHERE e.task_id = t.id AND e.scope_id = t.wg_id AND e.kind = 'task.meta'"
    " ORDER BY e.scope_seq DESC LIMIT 1),"
    " t.github_identity, t.agent_profile, t.number,"
    " (SELECT e.id FROM hub.event e WHERE e.task_id = t.id AND e.scope_id = t.wg_id AND e.kind = 'task.agent_name'"
    " ORDER BY e.scope_seq DESC LIMIT 1),"
    " t.analysis, t.status, t.urgency, t.assignee_id, t.topic_id, t.placement_device_id, t.placement_vm_id,"
    " (SELECT jsonb_agg(jsonb_build_object('mode', m.mode, 'version', m.version, 'chosen_by', m.chosen_by,"
    " 'way', m.way, 'origin_task', m.origin_task,"
    " 'changed_at', to_char(m.changed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.MS\"Z\"')) ORDER BY m.mode)"
    " FROM hub.task_mode m WHERE m.task_id = t.id AND m.state = 'on'),"
    " t.completed_by,"
    " (SELECT min(s.draft_missing_since) FROM hub.session s WHERE s.task_id = t.id AND t.state <> 'closed'"
    " AND NOT EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.task_id = t.id AND l.outcome IS DISTINCT FROM 'closed')),"
    " (SELECT count(*) FROM hub.pr_link l WHERE l.task_id = t.id),"
    " (SELECT count(*) FROM hub.pr_link l WHERE l.task_id = t.id AND l.outcome IS NULL)"
)
"""The task columns: `TASK_FIELDS`, then the chosen device and VM (ADR-075; `placement` only when one is chosen) and
the working modes that are on (ADR-098 section 3; `modes` only when there is one), who booked a closed task as
completed (HOT-53; `completed_by` only when known), the "no PR" mark (contracts/changes/DRAFT-PR.md;
`no_pr_at` only while a session reported a first change and the task has no linked pull request that is open or
merged) and the numbers of the task's links and of those without an outcome (`pr_links`, `pr_open`, always)."""
SESSION_FIELDS = (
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
    "context_restore",
    "context_reason",
    "github_identity",
    "triggered_by",
    "interrupted_at",
    "failover_of",
    "cut",
    "agent_profile",
    "agent_path",
    "recovery_of",
    "recovery_cause",
    "recovery_attempt",
)
SESSION_COLUMNS = (
    "id, task_id, org_id, wg_id, owner_id, device_id, vm_id, parent_session_id, origin_operation_id, depth, state,"
    " state_reason, model_access, model_id, agent_kind, agent_version, estimate_ms, created_at, ready_at,"
    " first_working_at, ended_at, context_restore, context_reason, github_identity, triggered_by,"
    " CASE WHEN interruption_ended_at IS NULL OR interruption_ended_at < interrupted_at THEN interrupted_at END,"
    f" failover_of, {failover_cut_sql('hub.session.failover_of')}, agent_profile, agent_path, recovery_of,"
    " recovery_cause, recovery_attempt"
)
USAGE_FIELDS = (
    "requests",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "thinking_tokens",
    "cost_micro_usd",
    "cost_basis",
    "context_used_tokens",
    "context_window_tokens",
    "last_provider",
    "updated_at",
)
VM_FIELDS = (
    "vm_id",
    "device_id",
    "wg_id",
    "state",
    "golden_version",
    "cpus",
    "memory_mib",
    "disk_gib",
    "created_at",
    "state_at",
)


def as_json(value: Any) -> Any:
    """A column value as JSON: UUIDs as text, times in the API form, the rest unchanged."""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return format_time(value)
    return value


def _zip(names: tuple[str, ...], row: tuple[Any, ...]) -> dict[str, Any]:
    return {name: as_json(value) for name, value in zip(names, row, strict=True)}


def _task(row: tuple[Any, ...]) -> dict[str, Any]:
    found = _zip(TASK_FIELDS, row[: len(TASK_FIELDS)])
    device, vm, modes, completed_by, first_change, links, unended = row[len(TASK_FIELDS) :]
    if device is not None:
        found["placement"] = {"device_id": str(device), "vm_id": vm}
    if modes is not None:
        found["modes"] = modes
    if completed_by is not None:
        found["completed_by"] = completed_by
    if first_change is not None:
        found["no_pr_at"] = as_json(first_change + NO_PR_AFTER)
    action = waiting_action(found["state"], found["state_reason"], device is not None)
    if action is not None:
        found["waiting_action"] = action
    found["pr_links"], found["pr_open"] = links, unended
    return found


def task_json(connection: Connection, task_id: UUID | str) -> dict[str, Any] | None:
    """The task row in the API form, None for an unknown task."""
    row = connection.execute(f"SELECT {TASK_COLUMNS} FROM hub.task t WHERE t.id = %s", (task_id,)).fetchone()
    return None if row is None else _task(row)


def task_rows(connection: Connection, where: str, params: list[Any], column: str) -> list[tuple[Any, ...]]:
    """Raw task rows (`TASK_COLUMNS`) of a filtered list, newest first by `column` (a fixed column name), then ID."""
    return connection.execute(
        f"SELECT {TASK_COLUMNS} FROM hub.task t WHERE {where} ORDER BY {column} DESC, t.id DESC LIMIT %s", params
    ).fetchall()


def task_row_json(row: tuple[Any, ...]) -> dict[str, Any]:
    """A raw task row (`TASK_COLUMNS`) in the API form."""
    return _task(row)


def session_json(connection: Connection, session_id: UUID | str) -> dict[str, Any] | None:
    """The session row in the API form, None for an unknown session."""
    row = connection.execute(f"SELECT {SESSION_COLUMNS} FROM hub.session WHERE id = %s", (session_id,)).fetchone()
    return None if row is None else _zip(SESSION_FIELDS, row)


def task_sessions(connection: Connection, task_id: UUID | str) -> list[dict[str, Any]]:
    """The sessions of a task as a tree order: by depth, then creation."""
    rows = connection.execute(
        f"SELECT {SESSION_COLUMNS} FROM hub.session WHERE task_id = %s ORDER BY depth, created_at, id", (task_id,)
    ).fetchall()
    return [_zip(SESSION_FIELDS, row) for row in rows]


def session_transitions(connection: Connection, session_id: UUID | str, limit: int) -> list[dict[str, Any]]:
    """The newest `limit` transitions of a session, ascending."""
    rows = connection.execute(
        "SELECT seq, state, reason, at, received_at FROM (SELECT * FROM hub.session_transition WHERE session_id = %s"
        " ORDER BY seq DESC LIMIT %s) newest ORDER BY seq",
        (session_id, limit),
    ).fetchall()
    return [_zip(("seq", "state", "reason", "at", "received_at"), row) for row in rows]


def task_transitions(connection: Connection, task_id: UUID | str, limit: int) -> list[dict[str, Any]]:
    """The newest `limit` transitions of a task, ascending."""
    rows = connection.execute(
        "SELECT seq, state, reason, at FROM (SELECT * FROM hub.task_transition WHERE task_id = %s"
        " ORDER BY seq DESC LIMIT %s) newest ORDER BY seq",
        (task_id, limit),
    ).fetchall()
    return [_zip(("seq", "state", "reason", "at"), row) for row in rows]


def usage_json(connection: Connection, session_id: UUID | str) -> dict[str, Any] | None:
    """The usage counter of a session, None before the first usage report."""
    row = connection.execute(
        f"SELECT {', '.join(USAGE_FIELDS)} FROM hub.usage_counter WHERE session_id = %s", (session_id,)
    ).fetchone()
    return None if row is None else _zip(USAGE_FIELDS, row)


def vm_json(connection: Connection, vm_id: str | None) -> dict[str, Any] | None:
    """The VM row of a session, None without a VM."""
    if vm_id is None:
        return None
    row = connection.execute(
        "SELECT id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at"
        " FROM hub.vm WHERE id = %s",
        (vm_id,),
    ).fetchone()
    return None if row is None else _zip(VM_FIELDS, row)


def session_frame(connection: Connection, session_id: UUID | str) -> dict[str, Any]:
    """The data of the stream frame `session`: the row and its newest transition."""
    newest = session_transitions(connection, session_id, 1)
    return {"session": session_json(connection, session_id), "transition": newest[0] if newest else None}
