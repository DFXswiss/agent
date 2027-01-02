"""Outbox handler extension of the contexts area (ADR-027 section 4 `<area>/outbox.py:HANDLERS`, ADR-030, ADR-072
section 7).

It runs after the base handler of the item kind `audit` (which checked the action, its detail and `device:session`
and wrote the audit row) in the same savepoint. For the two restore outcomes a runner reports on a new main session

- `session.context_restored {object_id, workspace, stale, unsaved?}`: `context_restore = restored`; the reason is
  `workspace_from_git` or `workspace_unsaved` for a checkpoint without workspace (`git`: git held all of it, the
  session checks its repositories out again; `git_unsaved`: changes git did not hold are lost or were not counted -
  ADR-072 addendum 2026-12-12), `workspace_partial` or `workspace_omitted` when the workspace of a checkpoint sealed
  before came back `partial` or not at all (`omitted`: too large), else `golden_switch` when the detail says `moved:
  golden` (ADR-093 section 4), none otherwise (`stale` and `unsaved` stay in the audit row),
- `session.context_fallback {reason}`: `context_restore = fallback`, `context_reason = reason` (the reported emergency
  path: the session continued with a new conversation),

it stores the outcome on the session row (the newest report wins), records the `session` frame for the org's
browsers (row and newest transition, as the other session frames) and, after the commit, counts it: the log line
`metric agent_hub_session_context_total result=<restored|fallback> reason=<reason or none>` and the process counter
`COUNTS` (the hub has no Prometheus exposition; the durable record is the audit row). Other audit actions pass
unchanged. The base handler already refused a session that is unknown or not the device's; both actions need
`session_id` (`400 request_invalid` otherwise, the item is `rejected`).

The "no PR" mark (contracts/changes/DRAFT-PR.md, docs/pull-request-lifecycle.md "Draft publication"): for
`session.pr_missing {since}` - the session's task made its first change of a repository for which its guest knew no
pull request (`agent_guest.draftpr`) - it stores `since` on the session row (`draft_missing_since`; the first report
stays) and records the `task` frame. The task row names `no_pr_at` - the earliest first change of its sessions plus
`agent_hub.sessions.rows.NO_PR_AFTER` - while the task has no linked pull request that is open or merged (a link whose
`outcome` is `closed` does not count); the task list shows "No PR" from that time on, so nothing has to be written
when it passes. A change of the task's links sends the frame again (`agent_hub.contexts.store.mark_frame`). Like the
restore outcomes it writes the session row after the audit row of the base handler and takes no task lock. The action
needs `session_id` as well.

The facts of a conversation that no longer fits (ADR-064 section 1a): for `session.context_fact {fact, at}` -
`overflow`, `compaction_started`, `compaction_finished`, `turn_failed`, `turn_finished` or `answered`, carried by the
runner from its guest - it stores `at`, the time of the guest's record, in the session row's column of that fact
(`FACT_COLUMNS`; a later report replaces an earlier one only when its time is not older, the audit rows keep every
one), so the facts
are ordered as the guest saw them, also when one push carries several; and the push's receive time in
`context_fact_received_at`, from which the hub counts its grace. The decision is the hub's own,
`agent_hub.sessions.overflow`. The action needs `session_id` too.

What a device proves about a main session at rest (ADR-4681 section 8): for `session.rest
{workspace, terminal, attaches?}` it stores them on the session row with the seq of the session's newest transition, the
rest the report is about (`rest_seq`, `rest_workspace`, `rest_terminal`, `rest_attaches`, `rest_at`), and derives the
task's attention record again. It stores nothing when that transition is no rest: the session works again, and the next
rest brings a report of its own. A runner that names `attaches` queues the report under the lock its transitions need
too, so the order of the outbox is the order of the facts; `attaches` is the number of the newest terminal the report
covers, and a greater one (`terminal_attaches`, `agent_hub.terminal.routes`) keeps the task open. A report without it
proves neither: it is of an older runner, and its task is not closed on it. A subagent's session is refused. The rules
that close a task read it (`agent_hub.tasks.pending.unsaved_sql`), and a close that waited for the report is looked at
right after the commit (`_WAITED`, `completion.report_holds`).

What became of the final archive of a subagent that ended (ADR-5806 step 4): for `session.archive {state, reason?,
unsaved?, object_id?}` it stores the report on the session row (`agent_hub.contexts.archives.reported`, which holds
the rules of which report counts). A main session is refused, and so is `taken` or `refused` without its object.
"""

from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Mapping
from functools import partial
from typing import cast
from uuid import UUID

from agent_hub.attention import store as attention
from agent_hub.contexts import archives
from agent_hub.errors import HubError
from agent_hub.jobs import wake
from agent_hub.outbox.base import Handler, ItemContext, moment
from agent_hub.outbox.bodies import AuditBody
from agent_hub.sessions import rows
from agent_hub.tasks import completion, looks
from agent_hub.tasks.pending import REST

LOG = logging.getLogger("agent_hub.contexts")
METRIC = "agent_hub_session_context_total"
PR_MISSING = "session.pr_missing"
CONTEXT_FACT = "session.context_fact"
FACT_COLUMNS = {
    "overflow": "overflow_at",
    "compaction_started": "compaction_started_at",
    "compaction_finished": "compaction_finished_at",
    "turn_failed": "turn_failed_at",
    "turn_finished": "turn_finished_at",
    "answered": "answered_at",
}
"""The column of `hub.session` each fact of `session.context_fact` sets (`agent_hub.sessions.overflow`)."""
OUTCOMES = {"session.context_restored": "restored", "session.context_fallback": "fallback"}
WORKSPACE_REASONS = {
    "partial": "workspace_partial",
    "omitted": "workspace_omitted",
    "git": "workspace_from_git",
    "git_unsaved": "workspace_unsaved",
}
"""The `workspace` of a restore that the session row names as its `context_reason`: `git`/`git_unsaved` of a
checkpoint without workspace (the hub stores no copies of code, ADR-072 addendum 2026-12-12)."""
MOVED_REASON = "golden_switch"
"""`context_reason` of a complete restore after the session's VM was switched to a newer golden (ADR-093 section 4)."""
SESSION_REST = "session.rest"
SESSION_ARCHIVE = "session.archive"
REST_STATES = ("idle", "suspended", "stopped", "failed")
_REST = (
    "UPDATE hub.session s SET rest_seq = t.seq, rest_workspace = %(workspace)s, rest_terminal = %(terminal)s,"
    " rest_attaches = %(attaches)s, rest_at = %(now)s"
    " FROM (SELECT seq, state FROM hub.session_transition WHERE session_id = %(session)s"
    " ORDER BY seq DESC LIMIT 1) t WHERE s.id = %(session)s AND t.state = ANY(%(states)s)"
)
"""The report is about the rest the session's newest transition says it is in (module docstring)."""
_WAITED = (
    "SELECT t.state = 'idle' AND t.open_todos = 0 AND (t.state_at <= %(rested)s OR (SELECT true FROM hub.pr_link l"
    " WHERE l.task_id = t.id AND l.session_id IS NOT NULL AND l.outcome IS NOT NULL LIMIT 1) IS NOT NULL)"
    " FROM hub.task t WHERE t.id = %(task)s"
)
"""Only the report may have been missing for the close of the task: it rested long enough, or a pull request of it
ended."""
COUNTS: Counter[tuple[str, str]] = Counter()
_lock = threading.Lock()


def count(result: str, reason: str) -> None:
    """Count one outcome (after the commit) and write the metric line."""
    with _lock:
        COUNTS[(result, reason)] += 1
    LOG.info("metric %s result=%s reason=%s", METRIC, result, reason)


def restore_outcome(item: ItemContext, body: AuditBody) -> None:
    """Store a reported restore outcome on the session row (module docstring)."""
    result = OUTCOMES.get(body.action)
    if result is None:
        return
    if body.session_id is None:
        raise HubError("request_invalid")
    reason = body.detail.get("reason") if result == "fallback" else WORKSPACE_REASONS.get(body.detail["workspace"])
    if result == "restored" and reason is None and body.detail.get("moved") == "golden":
        reason = MOVED_REASON
    row = cast(
        tuple[UUID],
        item.connection.execute(
            "UPDATE hub.session SET context_restore = %s, context_reason = %s WHERE id = %s RETURNING org_id",
            (result, reason, body.session_id),
        ).fetchone(),
    )
    item.effects.org_frame(row[0], "session", rows.session_frame(item.connection, str(body.session_id)))
    item.after.append(lambda: count(result, reason or "none"))


def pr_missing(item: ItemContext, body: AuditBody) -> None:
    """Mark the session's task "no PR" (module docstring)."""
    if body.action != PR_MISSING:
        return
    if body.session_id is None:
        raise HubError("request_invalid")
    row = item.connection.execute(
        "UPDATE hub.session SET draft_missing_since = COALESCE(draft_missing_since, %s) WHERE id = %s"
        " RETURNING org_id, task_id",
        (moment(body.detail["since"]), body.session_id),
    ).fetchone()
    org_id, task_id = cast(tuple[UUID, UUID], row)
    item.effects.org_frame(org_id, "task", rows.task_json(item.connection, task_id) or {})


def context_fact(item: ItemContext, body: AuditBody) -> None:
    """Store a fact of the session's conversation with the guest's time and the push's receive time (module
    docstring)."""
    if body.action != CONTEXT_FACT:
        return
    if body.session_id is None:
        raise HubError("request_invalid")
    column = FACT_COLUMNS[body.detail["fact"]]  # the detail was checked against its schema (a closed list)
    item.connection.execute(
        # a column of the closed `FACT_COLUMNS`; an older report arriving late never replaces a newer one
        f"UPDATE hub.session SET {column} = GREATEST({column}, %s), context_fact_received_at = %s WHERE id = %s",
        (moment(body.detail["at"]), item.push.now, body.session_id),
    )


def _book_reports() -> None:
    """The job that books the agents' own reports runs now (`agent_hub.attention.jobs`)."""
    wake("attention.recheck")


def session_rest(item: ItemContext, body: AuditBody) -> None:
    """Keep what the device proved about a main session at rest (module docstring)."""
    if body.action != SESSION_REST:
        return
    if body.session_id is None:
        raise HubError("request_invalid")
    row = item.connection.execute("SELECT task_id, depth FROM hub.session WHERE id = %s", (body.session_id,)).fetchone()
    if row is None or row[1] != 0:
        raise HubError("request_invalid")
    parameters = {
        "session": body.session_id,
        "states": list(REST_STATES),
        "workspace": body.detail["workspace"],
        "terminal": body.detail["terminal"],
        "attaches": body.detail.get("attaches"),
        "now": item.push.now,
    }
    if item.connection.execute(_REST, parameters).rowcount:
        task = cast(UUID, row[0])
        attention.refresh(item.connection, task, item.push.now, item.effects)
        waited = item.connection.execute(_WAITED, {"task": task, "rested": item.push.now - REST}).fetchone()
        if waited is not None and waited[0]:
            item.after.append(partial(looks.CLOSES.add, [task]))
        if completion.report_holds(item.connection, task):
            item.after.append(_book_reports)


def session_archive(item: ItemContext, body: AuditBody) -> None:
    """Keep what a device reports about the final archive of a subagent that ended (ADR-5806 step 4,
    `archives.reported`): only for a subagent's session, and `taken` and `refused` name their object
    (`400 request_invalid` otherwise, the item is `rejected`)."""
    if body.action != SESSION_ARCHIVE:
        return
    if body.session_id is None:
        raise HubError("request_invalid")
    state = body.detail["state"]
    named = body.detail.get("object_id")
    if not archives.is_child(item.connection, body.session_id) or (state != archives.NONE and named is None):
        raise HubError("request_invalid")
    archives.reported(
        item.connection,
        session_id=body.session_id,
        state=state,
        reason=body.detail.get("reason"),
        unsaved=body.detail.get("unsaved"),
        object_id=None if named is None else UUID(named),
        now=item.push.now,
    )


def audit(item: ItemContext, body: AuditBody) -> None:
    """The audit actions of this area: the restore outcomes, the "no PR" mark, the facts of a conversation, what a
    device proved about a session at rest and what became of a subagent's final archive."""
    restore_outcome(item, body)
    pr_missing(item, body)
    context_fact(item, body)
    session_rest(item, body)
    session_archive(item, body)


HANDLERS: Mapping[str, Handler] = {"audit": audit}
