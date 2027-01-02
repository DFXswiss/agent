"""Reading task and session rows in their API form (contracts `api/objects.json`: `task_row`, `session_row`,
`session_transition`, `task_transition`, `usage`, `vm_row`).

Rows carry metadata only (02-data-model.md section 2.4): the title of a task lives in its `task.meta` events, prompts
and output in events. In a task row `main_session_id` is the **current** main session (the newest session of depth
0: a follow-up prompt after `stopped`/`failed` creates a new one, 03-api.md section 4.6.3) and `title_event_id` the
newest `task.meta` event of the task. A session row also names how a new main session continued the conversation
(`context_restore`: `restored` from the task's checkpoint, `fallback` with `context_reason` when it had to start a new
conversation, null while nothing was reported; ADR-072 section 7). `github_identity` is the GitHub identity chosen
for the session (ADR-078 section 3, null without a choice); a task row's `model_id` the model chosen for the task
(KONZEPT E-65, ADR-641 section 1; null: the owner's default), a session row's `model_id` the model it runs on and
`binding` the provider family and model it is bound to for its lifetime (`{family, model_id}`, ADR-791; null until
its first transition that reported a model access; `openrouter` for a session bound to DFX access, else the family of
the session's own combination, else of its task's, ADR-1027: `bound_family` tells only DFX access from the others),
each model with its name beside it (`model_label`, read with the row from `hub.model_name`, `agent_hub.models.names`);
`combination_detail`, only while its reason is
`combination_unavailable`, names the missing part of its task's combination (ADR-1027 section 6, `SESSION_COLUMNS`);
`triggered_by` who triggered it (the author of the prompt
a main session was created for, the triggering person of a child session's `subagent.request`, null when unknown;
ADR-083 section 2). `interrupted_at` is set while the session's device has failed (ADR-087 section 2, null otherwise
and once the session ended: an ended session is no longer interrupted), `failover_of` names, for a session the hub
started on another device after a device failure, the lost session it continues (ADR-087 section 3); `recovery_of`,
`recovery_cause` and `recovery_attempt` name, for the hub's automatic next attempt after a failure the platform is
responsible for, the failed session, its failure reason and the number of the attempt (ADR-371), and
`recovery_not_before` the time the attempt continues by itself while it still waits for that time unplaced (null once
a device has it, once it ended - a person stopped it or its task was closed while it waited - and for every other
session). `agent_profile` is
the rights profile snapshot of a task (for its main sessions) or of a child started with a profile of its own
(`{name, operations, reads}`, null without;
ADR-094 section 1): a child without one works with what its parent has. The handles of ADR-095 section 1 (KOR-52): a
task row names the task's `number` in its organization and `name_event_id`, the newest `task.agent_name` event of the
task (the main agent's name, null without one); a session row its `agent_path` (null for a main session).
`analysis` marks an analysis task with its scope and period (`{scope, since, until}`, null for every other task;
ADR-097 section 1). The ticket fields of ADR-107 (E-41): `status` (`todo`, `inProgress`, `completed`), `urgency`
(`low`, `normal`, `high`, `urgent`), `assignee_id` (the responsible user, null without one) and `topic_id` (the topic,
null without one); a captured task has no session, so its `main_session_id` is null. `handling` is how the task is
handled (`todo`, `session`, `orchestrator`; ADR-1012 section 1), always sent. `modes` lists the working modes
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
`serving_org_id` is sent only for a hosted orchestrator (ADR-320) that failed for want of an access while an
organization of its owner serves it: that organization, as the last access decision of its main session found it
(`agent_hub.models.access.POOL`). A login of one of its subscriptions continues the task, never the owner's own access
(ADR-371 section 1).
`agent_program` is the agent program the task runs, sent for every task (contracts/changes/TASK-AGENT-PROGRAM.md): a
client reads it and assumes no program for a task without a `combination`.
`compaction` (ADR-5798) is the choice of the earlier compaction stored with the task (`chosen`) and what holds for its
main session (`early`, `tokens`, `reason`), by the hub's one rule (`agent_hub.sessions.compaction.shown`), always sent.
`waits` (ADR-4759) lists every part of the task that waits or is unknown, the oldest first, also while another part
works: `{cause, since, until, session_id, operation_id}` as `agent_hub.sessions.work` derived it, stored with the state.
`cut` (ADR-631 section 6 step 4): with `failover_of`, it names a session whose turn was cut on a device short of room,
so this session repeats it after a move, not after a device failure.
`model_outdated` (ADR-641 section 2 as amended 2026-12-12): with `failover_of`, it names a session the hub ended
`model_outdated` - its start waited on a device that does not run the task's chosen model when the model was chosen
(`agent_hub.models.choice.replace_outdated`) - so this session continues it on a device that does, not after a device
failure. When that ended start itself continued an earlier session (`failover_of` set: the successor of a session lost
with its device, or an attempt of such a chain), its successor takes over the start's marks and names the earlier
session: `model_outdated` is then false and `cut` is that session's, because it continues the earlier session.
`runner_not_updated`: with `failover_of`, it names a resting session the hub ended `runner_not_updated` - its device
stayed online but below the minimum runner version for `agent_hub.failover.outdated.GRACE` - so this session continues
it on an updated device, not after a device failure.

The facts the clients show are computed here once and served with every row (KONZEPT E-58, contracts/changes/
TASK-SESSION-FACTS.md); web client and agent tool show them and compute none of them:

- `runtime_ms` and `runtime_since` (`runtime`): a task runs from `created_at` to `closed_at`, a session from
  `first_working_at` (else `created_at`) to `ended_at`. An object with its end carries the whole runtime in
  `runtime_ms` and `runtime_since` null; one whose clock runs (an open task; a session that has not ended and is not
  `suspended`) carries `runtime_ms` null and in `runtime_since` the start the client's clock counts from; anything
  else (a paused session, a closed task without `closed_at`) shows no runtime and carries both null. This is the
  elapsed time shown on the task page, not the consumption figure `runtime` (the sum of the sessions' lifetimes,
  `agent_hub.consumption.read`).
- `last_change_at` of a task: its last activity or its last state change, whichever is later.
- `actions` of a task (`task_actions`): what may be done to it by its state; the client adds the writer right it
  verified itself.
- `meaning` of a session (ADR-4759): what it does, `{kind, cause, since}` with `work`, `wait`, `rest`, `end` or
  `unknown`, stored where the hub derives the task (`agent_hub.sessions.work.served`).
- `running` of a session: it has not ended (`derive.FINAL`); `controls`: `interrupt` while a turn runs
  (`controls.INTERRUPTIBLE`) and `stop` until it begins to end (`derive.ENDING`), the two actions of
  `POST /v1/sessions/{session}/control`.
- `effective_profile` of a session: the profile it works with (`agent_hub.profiles.store.effective_many`, one query for
  all rows of an answer: its own, its ancestors' and its task's snapshot intersected, named after the innermost), null
  without any (every right). A change of the task's profile sends the `session` frame of each of its sessions
  (`agent_hub.profiles.routes.set_task_profile`, `task_session_frames`).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.derive import waiting_action
from agent_hub.crypto.encoding import format_time
from agent_hub.db.arrays import uuid_array
from agent_hub.features import WORK_MANAGEMENT, Switches
from agent_hub.models.names import label_sql
from agent_hub.profiles import store as profiles
from agent_hub.profiles.model import ORCHESTRATOR
from agent_hub.scheduler import settings
from agent_hub.sessions import compaction
from agent_hub.sessions.controls import INTERRUPTIBLE
from agent_hub.sessions.derive import (
    CLOSED,
    ENDING,
    FINAL,
    SUSPENDED,
    failover_cut_sql,
    model_outdated_sql,
    runner_not_updated_sql,
)
from agent_hub.sessions.work import served

Connection = psycopg.Connection[Any]
TASK_ACTIONS = ("close", "rename_agent", "set_identity", "set_profile", "set_modes", "start_agent")
"""The actions of a task row (`task_actions`): close it, rename its main agent, choose its GitHub identity, its rights
profile and its working modes, and start an agent for a task without a main session."""
SESSION_CONTROLS = ("interrupt", "stop")
"""The controls of a session row, the actions of `POST /v1/sessions/{session}/control`."""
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
    "model_id",
    "agent_profile",
    "number",
    "name_event_id",
    "analysis",
    "handling",
    "status",
    "urgency",
    "assignee_id",
    "topic_id",
)


def monitor_joins(task_id: str) -> str:
    """The LEFT JOINs of a task's monitor record (`mo`) and of its mode `monitor` while that is on (`tm`), for the task
    whose ID is the SQL expression `task_id`."""
    return (
        f"LEFT JOIN hub.monitor mo ON mo.task_id = {task_id} LEFT JOIN hub.task_mode tm ON tm.task_id = {task_id}"
        " AND tm.mode = 'monitor' AND tm.state = 'on'"
    )


MONITOR_STATE = (
    "CASE WHEN tm.task_id IS NOT NULL AND t.state <> 'closed' THEN coalesce(mo.state, 'running')"
    " WHEN mo.task_id IS NOT NULL OR tm.task_id IS NOT NULL THEN 'off' END"
)
"""SQL over a task `t` and its `monitor_joins`: the state of the task's monitor as `GET /v1/tasks/{task}/monitor` names
it (ADR-940 section 8): the record's state while the mode `monitor` is on and the task open (`running` while no record
is written yet, the defaults of `agent_hub.monitor.store.virtual`); `off` for a monitor whose mode is off or whose task
is closed (closing the task ends the monitor, ADR-940 sections 1 and 6); NULL for a task that never had the mode. The
rule of `agent_hub.monitor.store.active` in SQL, and the one derivation of the task row (`MONITOR_STATE_SQL`);
the list `GET /v1/monitors` reads the same states in its own way (`agent_hub.monitor.routes.ON_SQL`)."""
MONITOR_STATE_SQL = f"SELECT {MONITOR_STATE} FROM (SELECT t.id AS id) x {monitor_joins('x.id')}"
"""SQL over a task `t`: `MONITOR_STATE` in the row's own statement (one LEFT JOIN on `hub.monitor` and the mode, never a
read per row)."""
_PR_LINKS_PER_ROW = (
    "NOT EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.task_id = t.id AND l.outcome IS DISTINCT FROM 'closed')",
    "(SELECT count(*) FROM hub.pr_link l WHERE l.task_id = t.id)",
    "(SELECT count(*) FROM hub.pr_link l WHERE l.task_id = t.id AND l.outcome IS NULL)",
)
"""The three figures of a task's links in `TASK_COLUMNS`, each read for its row: no link that is open or merged, the
number of links, the number without an outcome."""


def pr_links_join(page: str, alias: str) -> str:
    """The LEFT JOIN of the figures of the links of every task of `page` (a relation with the column `id`, for example a
    CTE of a page's tasks) as `alias` (`total`, `open`, `live`): one read of `hub.pr_link` for the whole page, for
    `task_columns(alias)`. The figures per row would read the links three times per row, and inside a subquery the
    planner can estimate the links of a task only as the average over all tasks, which scans the table when a few tasks
    hold many links (the volume data set: 1,000 links of two tasks, WM-08)."""
    return (
        f"LEFT JOIN (SELECT l.task_id, count(*) AS total, count(*) FILTER (WHERE l.outcome IS NULL) AS open,"
        f" bool_or(l.outcome IS DISTINCT FROM 'closed') AS live FROM hub.pr_link l"
        f" WHERE l.task_id IN (SELECT id FROM {page}) GROUP BY l.task_id) {alias} ON {alias}.task_id = t.id"
    )


def task_columns(pr_links: str | None = None) -> str:
    """`TASK_COLUMNS`; with `pr_links`, the alias of a `pr_links_join`, the three figures of the links come from it
    instead of one read per row - the same values (no row of the join: no link)."""
    live, total, open_ = (
        _PR_LINKS_PER_ROW
        if pr_links is None
        else (
            f"NOT coalesce({pr_links}.live, false)",
            f"coalesce({pr_links}.total, 0)",
            f"coalesce({pr_links}.open, 0)",
        )
    )
    return (
        "t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason, t.created_at, t.state_at, t.last_activity_at,"
        " t.closed_at,"
        " (SELECT s.id FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC"
        " LIMIT 1),"
        " (SELECT e.id FROM hub.event e WHERE e.task_id = t.id AND e.scope_id = t.wg_id AND e.kind = 'task.meta'"
        " ORDER BY e.scope_seq DESC LIMIT 1),"
        " t.github_identity, t.model_id, t.agent_profile, t.number,"
        " (SELECT e.id FROM hub.event e WHERE e.task_id = t.id AND e.scope_id = t.wg_id AND e.kind = 'task.agent_name'"
        " ORDER BY e.scope_seq DESC LIMIT 1),"
        " t.analysis, t.handling, t.status, t.urgency, t.assignee_id, t.topic_id, t.placement_device_id,"
        " t.placement_vm_id,"
        " (SELECT jsonb_agg(jsonb_build_object('mode', m.mode, 'version', m.version, 'chosen_by', m.chosen_by,"
        " 'way', m.way, 'origin_task', m.origin_task,"
        " 'changed_at', to_char(m.changed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.MS\"Z\"')) ORDER BY m.mode)"
        " FROM hub.task_mode m WHERE m.task_id = t.id AND m.state = 'on'),"
        " t.completed_by,"
        " (SELECT min(s.draft_missing_since) FROM hub.session s WHERE s.task_id = t.id AND t.state <> 'closed'"
        f" AND {live}),"
        f" {total},"
        f" {open_},"
        f" ({MONITOR_STATE_SQL}),"
        f"{_TASK_COLUMNS_REST}"
    )


_TASK_COLUMNS_REST = (
    " (SELECT jsonb_build_object('agent_program', c.agent_program, 'provider_family', c.provider_family,"
    " 'access_kind', c.access_kind, 'model_id', t.model_id) FROM hub.task_combination c WHERE c.task_id = t.id),"
    " t.status_id, t.resolution_id, t.status_at,"
    " t.issue_type, t.type_id, t.parent_id, t.color,"
    " (SELECT CASE WHEN hub.task_level(p.issue_type, p.type_id) = 'epic' THEN p.id ELSE p.parent_id END"
    " FROM hub.task p WHERE p.id = t.parent_id),"
    " (SELECT jsonb_build_object('topic_id', k.topic_id, 'number', k.number) FROM hub.task_key k"
    " WHERE k.task_id = t.id AND k.ended_at IS NULL),"
    " t.estimate_seconds, t.remaining_seconds,"
    " t.spent_seconds,"
    " t.start_date, t.due_date, t.sprint_id, t.points,"
    f" CASE WHEN t.state = 'failed' AND t.agent_profile->>'name' = '{ORCHESTRATOR}'"
    " AND t.state_reason IN ('model_access_unavailable', 'combination_unavailable') THEN"
    " (SELECT a.cause->>'pool_org' FROM hub.session_access a WHERE a.session_id = (SELECT s.id FROM hub.session s"
    " WHERE s.task_id = t.id AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1)) END,"
    " t.agent_program,"
    " t.waits,"
    " t.early_compaction"
)
TASK_COLUMNS = task_columns()
"""The task columns: `TASK_FIELDS`, then the chosen device and VM (ADR-075; `placement` only when one is chosen) and
the working modes that are on (ADR-098 section 3; `modes` only when there is one), who booked a closed task as
completed (HOT-53; `completed_by` only when known), the "no PR" mark (contracts/changes/DRAFT-PR.md;
`no_pr_at` only while a session reported a first change and the task has no linked pull request that is open or
merged), the numbers of the task's links and of those without an outcome (`pr_links`, `pr_open`, always), the state
of the task's monitor (`MONITOR_STATE_SQL`; `monitor_state` only for a task that has a monitor), the
combination the task is pinned to (ADR-1027, `agent_hub.agents.pinning`; `combination` only for a pinned task: a task
without a pin runs as before and names none), and the task's own status, resolution and the time of its last status
change (ADR-906 section 1; `status_id`, `resolution_id`, `status_at` only while the feature `work_management` is on,
`bind`), and its type, own type, parent, colour, epic and current key (ADR-906 section 2; `issue_type`, `type_id`,
`parent_id`, `color`, `epic_id` - derived from the parents when the row is read, stored nowhere - and
`key {topic_id, number}`, null without a key; likewise only while the feature is on), and its time (ADR-906 section 9;
`time {original, remaining, spent}`: the two estimates in seconds, null without one, and the time spent - the sum of
the task's live work logs, `agent_hub.worklogs.store`, read from `task.spent_seconds`, which the triggers
`work_log_spent` and `work_log_spent_void` keep equal to it, the same column the query field `time_spent` compares;
likewise only while the feature is on), and its start and due
date (ADR-906 section 5; `start_date`, `due_date`: calendar days `YYYY-MM-DD`, null without one; likewise only while
the feature is on), and its sprint and story points (ADR-906 section 4; `sprint_id` and `points`, null without one,
`agent_hub.workplan`; likewise only while the feature is on), then the organization that serves a hosted orchestrator
(`serving_org_id`, module docstring), then the agent program the task runs (`agent_program`, always: the one of its
combination, else what the hub runs a task without one with; the stored column `task.agent_program`, which the column's
default and the trigger `task_combination_program` write when the task or its combination is written, so no read
derives it - migration `20261231053644_task_agent_program`, KONZEPT E-101), the waits of the task (`waits`, always;
ADR-4759), and last the stored choice of the earlier compaction (`compaction`, always; ADR-5798). The rank
of a task
(ADR-906 section 3) is hub-internal and never a column of the row: a list ordered by it answers the order, never the
value (`agent_hub.boards.rank`)."""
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
    "model_outdated",
    "runner_not_updated",
    "agent_profile",
    "agent_path",
    "recovery_of",
    "recovery_cause",
    "recovery_attempt",
    "recovery_not_before",
    "binding",
    "meaning",
)
MODEL_OUTDATED_SQL = model_outdated_sql("hub.session.failover_of")
"""SQL of `model_outdated` (module docstring): the session `failover_of` names ended `model_outdated`."""
RUNNER_NOT_UPDATED_SQL = runner_not_updated_sql("hub.session.failover_of")
"""SQL of `runner_not_updated` (module docstring): the session `failover_of` names ended `runner_not_updated`."""
SESSION_COLUMNS = (
    "id, task_id, org_id, wg_id, owner_id, device_id, vm_id, parent_session_id, origin_operation_id, depth, state,"
    " state_reason, model_access, model_id, agent_kind, agent_version, estimate_ms, created_at, ready_at,"
    " first_working_at, ended_at, context_restore, context_reason, github_identity, triggered_by,"
    f" CASE WHEN state NOT IN ({', '.join(repr(state) for state in sorted(FINAL))})"
    " AND (interruption_ended_at IS NULL OR interruption_ended_at < interrupted_at) THEN interrupted_at END,"
    f" failover_of, {failover_cut_sql('hub.session.failover_of')}, {MODEL_OUTDATED_SQL}, {RUNNER_NOT_UPDATED_SQL},"
    " agent_profile, agent_path,"
    " recovery_of,"
    " recovery_cause, recovery_attempt,"
    " CASE WHEN recovery_of IS NOT NULL AND device_id IS NULL AND state = 'requested' THEN not_before END,"
    " CASE WHEN bound_family IS NOT NULL THEN jsonb_build_object('family', CASE WHEN bound_family = 'openrouter'"
    " THEN bound_family ELSE COALESCE((SELECT c.provider_family"
    " FROM hub.session_combination c WHERE c.session_id = hub.session.id), (SELECT c.provider_family"
    " FROM hub.task_combination c WHERE c.task_id = hub.session.task_id), bound_family) END,"
    " 'model_id', bound_model_id) END, meaning,"
    " CASE WHEN state_reason = 'combination_unavailable' THEN COALESCE((SELECT a.cause ->> 'detail'"
    " FROM hub.session_access a WHERE a.session_id = hub.session.id), 'device_runtime') END,"
    f" {label_sql('hub.session.model_id')}, {label_sql('hub.session.bound_model_id')}"
)
"""The session columns: `SESSION_FIELDS`, then `combination_detail` (ADR-1027 section 6; only while the session's
reason is `combination_unavailable`): the detail of the hub's access order that names the missing part (`relay`,
`credential`, `feature_off`), else `device_runtime` - the session waits unplaced because no device announces the
runtime of the task's program (`agent_hub.scheduler.load.no_runtime`), and has no order yet; last the names of the
model the session runs and of the one it is bound to (`agent_hub.models.names`)."""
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


_TASK_TIMES = ("state", "state_at", "last_activity_at", "created_at", "closed_at")
_SESSION_TIMES = ("state", "created_at", "first_working_at", "ended_at")


def runtime(start: datetime, end: datetime | None, running: bool) -> dict[str, Any]:
    """`runtime_ms` and `runtime_since` of a task or session row (module docstring): the whole runtime in whole
    milliseconds once the object has its end, else the start its clock counts from while it runs, else neither."""
    if end is not None:
        return {"runtime_ms": max(0, (end - start) // timedelta(milliseconds=1)), "runtime_since": None}
    return {"runtime_ms": None, "runtime_since": format_time(start) if running else None}


def task_actions(state: str, analysis: object, main_session_id: object, agent_profile: object) -> list[str]:
    """The actions of a task by its state (`TASK_ACTIONS`, in that order): none for a closed task; an open one may be
    closed and have its agent's name, identity and working modes chosen, its profile unless it is an analysis task
    (ADR-097 section 2: its profile only narrows, `agent_hub.profiles.routes`) or holds the built-in `orchestrator`
    (ADR-320 section 3: that profile never changes, `agent_hub.agents.hosted`), and an agent started while it has no
    main session (ADR-107 section 7)."""
    if state == CLOSED:
        return []
    found = ["close", "rename_agent", "set_identity"]
    orchestrator = isinstance(agent_profile, dict) and agent_profile.get("name") == ORCHESTRATOR
    if analysis is None and not orchestrator:
        found.append("set_profile")
    found.append("set_modes")
    if main_session_id is None:
        found.append("start_agent")
    return found


_state: dict[str, bool] = {}


def bind(switches: Switches) -> None:
    """Keep whether this hub process serves work management (ADR-906 section 11): while it does, a task row carries
    `status_id`, `resolution_id` and `status_at`. The app binds its switches when it is built
    (`agent_hub.app.create_app`); code that runs without an app answers the row of a hub with the feature off."""
    _state["work_management"] = switches.enabled(WORK_MANAGEMENT)


def _task(row: tuple[Any, ...]) -> dict[str, Any]:
    found = _zip(TASK_FIELDS, row[: len(TASK_FIELDS)])
    state, state_at, activity, created, closed = (row[TASK_FIELDS.index(name)] for name in _TASK_TIMES)
    found["last_change_at"] = as_json(max(state_at, activity))
    found.update(runtime(created, closed, state != CLOSED))
    found["actions"] = task_actions(state, found["analysis"], found["main_session_id"], found["agent_profile"])
    base = len(TASK_FIELDS)
    device, vm, modes, completed_by, first_change, links, unended, monitor = row[base : base + 8]
    combination, status, resolution, status_at = row[base + 8 : base + 12]
    issue_type, type_id, parent, color, epic, key, original, remaining, spent = row[base + 12 : base + 21]
    start, due, sprint, points, serving, program, waits, early = row[base + 21 :]
    found["agent_program"] = program
    found["waits"] = waits
    if combination is not None:
        found["combination"] = combination
    if serving is not None:
        found["serving_org_id"] = serving
    if device is not None:
        found["placement"] = {"device_id": str(device), "vm_id": vm}
    if modes is not None:
        found["modes"] = modes
    known = settings.access()
    window = compaction.window_of(None if known is None else known.catalog, found["model_id"])
    found["compaction"] = compaction.shown(found, early, window)
    if completed_by is not None:
        found["completed_by"] = completed_by
    if first_change is not None:
        found["no_pr_at"] = as_json(first_change + NO_PR_AFTER)
    action = waiting_action(found["state"], found["state_reason"])
    if action is not None:
        found["waiting_action"] = action
    found["pr_links"], found["pr_open"] = links, unended
    if monitor is not None:
        found["monitor_state"] = monitor
    if _state.get("work_management", False):
        found["status_id"], found["resolution_id"] = as_json(status), as_json(resolution)
        found["status_at"] = as_json(status_at)
        found["issue_type"], found["type_id"], found["parent_id"] = issue_type, as_json(type_id), as_json(parent)
        found["color"], found["epic_id"], found["key"] = color, as_json(epic), key
        found["time"] = {"original": original, "remaining": remaining, "spent": int(spent)}
        found["start_date"] = None if start is None else start.isoformat()
        found["due_date"] = None if due is None else due.isoformat()
        found["sprint_id"], found["points"] = as_json(sprint), points
    return found


def task_json(connection: Connection, task_id: UUID | str) -> dict[str, Any] | None:
    """The task row in the API form, None for an unknown task (`tasks_json` of the one task)."""
    return tasks_json(connection, [task_id]).get(UUID(str(task_id)))


def tasks_json(connection: Connection, task_ids: Sequence[UUID | str]) -> dict[UUID, dict[str, Any]]:
    """The task rows in the API form by task ID, in one query for all of them (ADR-1191); an unknown task is left
    out. Each row is the one `task_json` answers."""
    found = connection.execute(
        f"SELECT t.id, {TASK_COLUMNS} FROM hub.task t WHERE t.id = ANY(%b::uuid[])",
        ([UUID(str(task_id)) for task_id in task_ids],),
    ).fetchall()
    return {cast(UUID, row[0]): _task(tuple(row[1:])) for row in found}


def task_rows(
    connection: Connection, where: str, params: list[Any], order: Sequence[tuple[str, bool]]
) -> list[tuple[Any, ...]]:
    """Raw task rows (`TASK_COLUMNS`, then the value of each key of `order`) of a filtered list: `order` holds fixed
    expressions over `hub.task t`, each with whether it descends, and the task ID, descending, ends it. The last of
    `params` is the most rows. The page is found first, as IDs with their keys, and only its tasks get their columns
    and the figures of their links (`pr_links_join`): so the page can come from an index alone (ADR-1191)."""
    picked = ", ".join(f"{sql} AS k{index}" for index, (sql, _descending) in enumerate(order))
    ways = ["DESC" if descending else "ASC" for _sql, descending in order]
    first = ", ".join(f"{sql} {way}" for (sql, _descending), way in zip(order, ways, strict=True))
    again = ", ".join(f"page.k{index} {way}" for index, way in enumerate(ways))
    keys = ", ".join(f"page.k{index}" for index in range(len(order)))
    return connection.execute(
        f"WITH page AS MATERIALIZED (SELECT t.id, {picked} FROM hub.task t WHERE {where}"
        f" ORDER BY {first}, t.id DESC LIMIT %s) SELECT {task_columns('pl')}, {keys} FROM page"
        f" JOIN hub.task t ON t.id = page.id {pr_links_join('page', 'pl')} ORDER BY {again}, page.id DESC",
        params,
    ).fetchall()


def task_row_json(row: tuple[Any, ...]) -> dict[str, Any]:
    """A raw task row (`TASK_COLUMNS`) in the API form."""
    return _task(row)


def session_facts(state: str) -> dict[str, Any]:
    """`running` and `controls` of a session row by its state (module docstring)."""
    interrupt, stop = SESSION_CONTROLS
    controls = ([interrupt] if state in INTERRUPTIBLE else []) + ([stop] if state not in ENDING else [])
    return {"running": state not in FINAL, "controls": controls}


def _sessions(connection: Connection, found_rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    """Raw session rows (`SESSION_COLUMNS`) in the API form, the effective profiles of all of them in one query."""
    ids = [str(row[0]) for row in found_rows]
    effective = profiles.effective_many(connection, ids) if ids else {}
    result = []
    for session_id, full in zip(ids, found_rows, strict=True):
        row, (detail, label, bound_label) = full[: len(SESSION_FIELDS)], full[len(SESSION_FIELDS) :]
        found = _zip(SESSION_FIELDS, row)
        found["model_label"] = label
        found["meaning"] = served(found["state"], found["meaning"])
        if found["binding"] is not None:
            found["binding"] = {**found["binding"], "model_label": bound_label}
        if detail is not None:
            found["combination_detail"] = detail
        state, created, first_working, ended = (row[SESSION_FIELDS.index(name)] for name in _SESSION_TIMES)
        found.update(session_facts(state))
        clock = state not in FINAL and state != SUSPENDED
        found.update(runtime(created if first_working is None else first_working, ended, clock))
        profile = effective.get(session_id)
        found["effective_profile"] = None if profile is None else profile.as_json()
        result.append(found)
    return result


def session_json(connection: Connection, session_id: UUID | str) -> dict[str, Any] | None:
    """The session row in the API form, None for an unknown session."""
    row = connection.execute(f"SELECT {SESSION_COLUMNS} FROM hub.session WHERE id = %s", (session_id,)).fetchone()
    return None if row is None else _sessions(connection, [row])[0]


def task_sessions(connection: Connection, task_id: UUID | str, limit: int) -> list[dict[str, Any]]:
    """The first `limit` sessions of a task as a tree order: by depth, then creation."""
    found_rows = connection.execute(
        f"SELECT {SESSION_COLUMNS} FROM hub.session WHERE task_id = %s ORDER BY depth, created_at, id LIMIT %s",
        (task_id, limit),
    ).fetchall()
    return _sessions(connection, found_rows)


def task_session_page(
    connection: Connection, task_id: UUID, *, parent: UUID | None, before: tuple[datetime, UUID] | None, limit: int
) -> tuple[list[dict[str, Any]], tuple[datetime, UUID] | None]:
    """One page of a task's sessions, newest first (`created_at DESC, id DESC`), older than `before`; with `parent`
    only the sessions that session started itself. The second value is the place of the page's last row when more
    follow, else None.

    Two statements: the places of the page from the index `session_task`, then their rows by key. In one statement the
    planner expects the rows of the whole task and answers what `SESSION_COLUMNS` asks about `failover_of` with a scan
    of every session of the hub: 109 ms for a page of 10 of a task with 20,000 sessions (ADR-1191)."""
    clauses = ["task_id = %s"]
    values: list[Any] = [task_id]
    if parent is not None:
        clauses.append("parent_session_id = %s")
        values.append(parent)
    if before is not None:
        clauses.append("(created_at, id) < (%s, %s)")
        values.extend(before)
    places = connection.execute(
        f"SELECT created_at, id FROM hub.session WHERE {' AND '.join(clauses)}"
        " ORDER BY created_at DESC, id DESC LIMIT %s",
        (*values, limit + 1),
    ).fetchall()
    page = places[:limit]
    if not page:
        return [], None
    found_rows = connection.execute(
        f"SELECT {SESSION_COLUMNS} FROM hub.session WHERE id = ANY(%b::uuid[]) ORDER BY created_at DESC, id DESC",
        ([place[1] for place in page],),
    ).fetchall()
    return _sessions(connection, found_rows), page[-1] if len(places) > limit else None


def session_transitions(connection: Connection, session_id: UUID | str, limit: int) -> list[dict[str, Any]]:
    """The newest `limit` transitions of a session, ascending."""
    rows = connection.execute(
        "SELECT seq, state, reason, at, received_at FROM (SELECT * FROM hub.session_transition WHERE session_id = %s"
        " ORDER BY seq DESC LIMIT %s) newest ORDER BY seq",
        (session_id, limit),
    ).fetchall()
    return [_zip(("seq", "state", "reason", "at", "received_at"), row) for row in rows]


TRANSITIONS_OF = (
    "SELECT w.id, t.seq, t.state, t.reason, t.at, t.received_at FROM unnest(%s::uuid[]) AS w (id) CROSS JOIN LATERAL"
    " (SELECT * FROM hub.session_transition WHERE session_id = w.id ORDER BY seq DESC LIMIT %s) t ORDER BY w.id, t.seq"
)
"""The statement of `session_transitions_of`: one walk of the primary key per named session."""


def session_transitions_of(
    connection: Connection, session_ids: Sequence[UUID], limit: int
) -> dict[UUID, list[dict[str, Any]]]:
    """The newest `limit` transitions of each of several sessions by ID, ascending, in one query
    (`session_transitions` of each; a session without one has an empty list)."""
    found: dict[UUID, list[dict[str, Any]]] = {session: [] for session in session_ids}
    for session, *row in connection.execute(TRANSITIONS_OF, (uuid_array(found), limit)).fetchall():
        found[session].append(_zip(("seq", "state", "reason", "at", "received_at"), tuple(row)))
    return found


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


USAGE_OF = f"SELECT session_id, {', '.join(USAGE_FIELDS)} FROM hub.usage_counter WHERE session_id = ANY(%s::uuid[])"
"""The statement of `usage_jsons`."""


def usage_jsons(connection: Connection, session_ids: Sequence[UUID]) -> dict[UUID, dict[str, Any]]:
    """The usage counters of several sessions by ID in one query (`usage_json` of each; a session before its first
    usage report is missing)."""
    found = connection.execute(USAGE_OF, (list(session_ids),)).fetchall()
    return {UUID(str(row[0])): _zip(USAGE_FIELDS, row[1:]) for row in found}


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


def task_session_frames(connection: Connection, task_id: UUID | str) -> list[dict[str, Any]]:
    """The data of the stream frame `session` for every session of a task (tree order), in three queries: the rows,
    their effective profiles (`_sessions`) and their newest transitions."""
    found_rows = connection.execute(
        f"SELECT {SESSION_COLUMNS} FROM hub.session WHERE task_id = %s ORDER BY depth, created_at, id", (task_id,)
    ).fetchall()
    newest = {
        str(row[0]): _zip(("seq", "state", "reason", "at", "received_at"), row[1:])
        for row in connection.execute(
            "SELECT DISTINCT ON (t.session_id) t.session_id, t.seq, t.state, t.reason, t.at, t.received_at"
            " FROM hub.session_transition t JOIN hub.session s ON s.id = t.session_id WHERE s.task_id = %s"
            " ORDER BY t.session_id, t.seq DESC",
            (task_id,),
        ).fetchall()
    }
    return [{"session": row, "transition": newest.get(row["session_id"])} for row in _sessions(connection, found_rows)]


def session_frame(connection: Connection, session_id: UUID | str) -> dict[str, Any]:
    """The data of the stream frame `session`: the row and its newest transition (`session_frames` of the one
    session)."""
    session = UUID(str(session_id))
    return session_frames(connection, [session])[session]


def session_frames(connection: Connection, session_ids: Sequence[UUID]) -> dict[UUID, dict[str, Any]]:
    """The data of the stream frame `session` of several sessions by ID, each the row (null for an unknown session)
    and its newest transition, in three queries for all of them (ADR-1191): the rows, their effective profiles
    (`_sessions`) and their newest transitions. The rows and the transitions go out together, before the first answer
    is read: in a pipeline (`agent_hub.tasks.completion.report`) that saves a wait."""
    ids = list(session_ids)
    rows_sent = connection.execute(f"SELECT {SESSION_COLUMNS} FROM hub.session WHERE id = ANY(%b::uuid[])", (ids,))
    newest_sent = connection.execute(
        "SELECT DISTINCT ON (session_id) session_id, seq, state, reason, at, received_at"
        " FROM hub.session_transition WHERE session_id = ANY(%b::uuid[]) ORDER BY session_id, seq DESC",
        (ids,),
    )
    found_rows = rows_sent.fetchall()
    newest_rows = newest_sent.fetchall()
    sessions = {UUID(row["session_id"]): row for row in _sessions(connection, found_rows)}
    newest = {cast(UUID, row[0]): _zip(("seq", "state", "reason", "at", "received_at"), row[1:]) for row in newest_rows}
    return {session: {"session": sessions.get(session), "transition": newest.get(session)} for session in ids}
