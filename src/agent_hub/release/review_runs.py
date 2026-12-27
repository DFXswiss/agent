"""The release and security reviews a person started (`hub.release_review_run`, docs/platform/pull-request-records.md,
"How a release is recorded"): what the rest of the hub asks of them. The page and the start are
`agent_hub.release.review_page`.

A review is one ordinary task, bound to exactly one repository, pull request, head and type by a person's click. Its
result is the release record its main session gives (`agent_hub.operations.release_records`): `of_task` answers what a
task was started for, `finish` writes the result in the transaction that stores the record.

**No words from outside.** While a review runs, and while the task of a replaced one is still to be closed (`closing`,
`agent_hub.release.review_close`, within half a minute, or about 35 s right after a start of the hub), nobody may
put words into its session, so that nobody
talks it into a result and no words are lost in a task that closes: `require_none` refuses with `409 conflict` and the
reason `release_review_running`. Asked by the one way every event takes into the hub
(`agent_hub.events.store.append_events`) for the kinds of `WORDS` that name the task - a prompt, an entry of its
whiteboard or the edit of one, the text of a to-do -, and by the switching on of a working mode, whose driver writes
prompts; a person's terminal of such a session only shows it (`running`, `agent_hub.terminal.routes.client_side`). The
platform's own continuations of the task take none of these ways, and neither does a to-do its own sessions add: its
text is the sealed `operation.params` of their `task.todo_add`.

This module imports no other area of the hub, because the event store asks it. Lock order: the global audit lock before
a review's row, which every writer here holds already (`agent_hub.sessions.taskstate`, module docstring).

Every change of a review's state writes one `pr.release_review_run` audit row of codes, counts and IDs. That its result
is written on GitHub (`posted_at`, `agent_hub.release.record_status`) changes no state and is kept on its row alone.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
AUDIT = "pr.release_review_run"
RUNNING, PASSED, FAILED, ENDED = "running", "passed", "failed", "ended"
IS_RUNNING = "release_review_running"
"""The reason of refused words or a refused working mode (module docstring)."""
WORDS = frozenset({"prompt", "whiteboard.entry", "whiteboard.edit", "task.todo"})
"""The kinds of events by which a person puts words before the sessions of a task."""

DECIDES = (
    "state IN ('passed', 'failed')"
    " ORDER BY (CASE WHEN state = 'failed' THEN updated_at ELSE created_at END) DESC, state, task_id DESC LIMIT 1"
)
"""The end of a query of the reviews of one repository, commit and type: the finished one that decides for the commit,
whichever pull request it was started from (`release_review_run_head`). Reviews of two pull requests can overlap: a
failed one counts from its result (`updated_at`, which nothing changes after `finish`), a passed one from its start, and
of two at one time the failed one. So a pass decides only when no review of the commit failed after it was started. The
status on GitHub (`agent_hub.release.record_status`) and the page (`agent_hub.release.review_page`) both ask with it."""

_ANY_RUNNING = (
    "SELECT 1 FROM hub.release_review_run WHERE task_id = ANY(%s::uuid[]) AND (state = 'running' OR closing) LIMIT 1"
)
_OF_TASK = (
    "SELECT v.task_id, v.org_id, v.wg_id, v.repo_id, r.full_name, v.number, v.type, v.base, v.head_sha, v.state"
    " FROM hub.release_review_run v JOIN hub.core_repo r ON r.id = v.repo_id WHERE v.task_id = %s FOR UPDATE OF v"
)
_FINISH = (
    "UPDATE hub.release_review_run SET state = %(state)s, findings = %(findings)s, record_id = %(record)s,"
    " updated_at = %(now)s WHERE task_id = %(task)s AND state = 'running'"
)


@dataclass(frozen=True)
class Run:
    """What a task was started to review, and what became of it."""

    task: UUID
    org: UUID
    wg: UUID
    repo: UUID
    full_name: str | None
    """The repository's name in lower case; None for one the hub knows by its alias alone."""
    number: int
    type: str
    base: str
    head: str
    state: str


def running(connection: Connection, tasks: Collection[UUID | str]) -> bool:
    """Whether one of the tasks is a review that still runs, or a replaced one about to be closed (primary key)."""
    if not tasks:
        return False
    return connection.execute(_ANY_RUNNING, ([str(task) for task in tasks],)).fetchone() is not None


def require_none(connection: Connection, tasks: Collection[UUID | str]) -> None:
    """`409 conflict` with the reason `release_review_running` when one of the tasks is a running review."""
    if running(connection, tasks):
        raise HubError("conflict", detail={"reason": IS_RUNNING})


def of_task(connection: Connection, task: UUID) -> Run | None:
    """The review a task was started for, whatever became of it, its row held; None for every other task."""
    row = connection.execute(_OF_TASK, (task,)).fetchone()
    return None if row is None else Run(*row)


def finish(
    connection: Connection, run: Run, *, passed: bool, findings: int, record: UUID, session: UUID, now: datetime
) -> None:
    """The running review `run` has its result: the release record `record` of its main session."""
    state = PASSED if passed else FAILED
    params = {"state": state, "findings": findings, "record": record, "now": now, "task": run.task}
    if connection.execute(_FINISH, params).rowcount != 1:  # `of_task` held the row and answered `running`
        raise HubError("conflict", detail={"reason": "release_recorded"})
    append_audit(connection, audit_row(run, state, now, findings=findings, session=session))


def audit_row(
    run: Run,
    event: str,
    now: datetime,
    *,
    user: UUID | None = None,
    session: UUID | None = None,
    reason: str | None = None,
    findings: int | None = None,
) -> AuditRow:
    """One `pr.release_review_run` row: the event, the pull request, the type, why it ended and its findings."""
    return AuditRow(
        at=now,
        actor_kind="hub" if user is None else "user",
        actor_id=user,
        action=AUDIT,
        result="ok",
        org_id=run.org,
        wg_id=run.wg,
        task_id=run.task,
        session_id=session,
        target_kind="task",
        target_id=str(run.task),
        detail={"event": event, "pull": run.number, "type": run.type, "reason": reason, "findings": findings},
    )
