"""Tasks the system books as completed (HOT-53; 03-api.md sections 4.6 and 6.1, 02-data-model.md section 2.4).

The owner on 2026-12-01: "dann muss es auch im system so gebucht und angezeigt werden" - 31 of 72 tasks without an agent
were long done (their pull request merged or closed) and stayed open until a person closed each one.

**Outcomes** (`POST /v1/device/pr-outcomes` `{items: [{session_id, epoch, tag, outcome, at}]}`, `device:session`, 1 to
`MAX_ITEMS` items): the device that registered a pull request of a task (`hub.pr_link` with `session_id`,
`agent_hub.contexts.store.link_pr`) tells the hub what became of it - `merged` or `closed` at GitHub's time `at`, or
`open` again (a closed pull request reopened). Repository and number stay on the device; the hub stores only the
outcome, GitHub's time and its own time (`outcome_seen_at`) with the link. An item whose session is unknown, did not
run on the calling device or lies in a workgroup the device does not serve, or whose link is unknown, a person's or
another session's, answers `found: false` and changes nothing. The same outcome again changes nothing; a change is
audited `pr.outcome {epoch, outcome}` (actor the device, target the link). A task whose outcome changed and that this
request does not complete gets its `task` frame when it carries a "no PR" mark (`contexts.store.mark_frame`,
contracts/changes/DRAFT-PR.md): a pull request closed without a merge can bring the mark back.

**The rule** (`complete_if_done`, for every task of the request after its items, under the task lock): the system books
a task as completed when

1. it is not closed (`closed` otherwise);
2. it opened at least one pull request (a link with a session) and every one of them is `merged` or `closed`
   (`pulls_open` otherwise);
3. no agent works on it and nobody is asked: its attention record is `done` or `blocked` - the overview's "No agent"
   (`agent_hub.attention.derive.OVERVIEW`) - and no session of it is in a running state (`RUNNING`); `agent` otherwise;
4. nobody reopened it since its last outcome arrived: a task reopened (a transition out of `closed`, by a prompt or its
   status) at or after the newest `outcome_seen_at` stays open until a pull request ends again (`reopened`).

Then it is closed like `POST /v1/tasks/{task}/close` - every live session stops, `completed_by` is `system`
(`agent_hub.sessions.taskstate.completed_by` for the actor `hub`) - and audited `task.close {by: "system", reason:
"pulls_done", pulls, epoch, tag, outcome, at}`: the number of its pull requests and the link of the last one that
ended (the newest GitHub time) - the web client opens its sealed body to name it. A prompt
afterwards reopens it as every closed task (`agent_hub.tasks.service.add_prompt`).

The answer is `{items: [{epoch, tag, found, task?}]}` in the order asked; `task` (only for `found`) is `{task_id,
state}` with `state` `completed` (booked by this request), `closed` (already closed) or `open` with `waiting` (the
rule's step that did not hold: `pulls_open`, `agent` or `reopened`). The device asks again for a task that stays open:
the evaluation repeats at no cost of GitHub.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention import store as attention_store
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.contexts.store import mark_frame, own_session
from agent_hub.crypto.encoding import format_time
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.sessions import rows
from agent_hub.sessions.derive import CLOSED
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, TaskRow, audit, close_task, lock_task

Connection = psycopg.Connection[Any]
MAX_ITEMS = 50
OUTCOMES = ("merged", "closed", "open")
FINAL_OUTCOMES = ("merged", "closed")
OUTCOME_AUDIT = "pr.outcome"
REASON = "pulls_done"
NO_AGENT = ("done", "blocked")
"""Attention categories in which no agent works and nobody is asked (the overview's "No agent")."""
RUNNING = (
    "requested",
    "vm_assigning",
    "vm_ready",
    "sandbox_ready",
    "agent_starting",
    "prompt_delivering",
    "working",
    "resuming",
)
"""Session states in which an agent runs or starts."""
COMPLETED, ALREADY_CLOSED, OPEN = "completed", "closed", "open"
PULLS_OPEN, AGENT, REOPENED = "pulls_open", "agent", "reopened"


@dataclass(frozen=True)
class Item:
    """One checked item of the request body."""

    session_id: str
    epoch: int
    tag: str
    outcome: str
    at: datetime


@dataclass(frozen=True)
class Verdict:
    """The rule's answer for one task (module docstring)."""

    state: str
    waiting: str | None = None

    def json(self, task_id: UUID) -> dict[str, Any]:
        found: dict[str, Any] = {"task_id": str(task_id), "state": self.state}
        if self.waiting is not None:
            found["waiting"] = self.waiting
        return found


def _link(connection: Connection, view: DeviceView, device: UUID, item: Item) -> tuple[UUID, UUID, UUID] | None:
    """`(org, workgroup, task)` of the item's link when the calling device may report it (module docstring)."""
    try:
        session = own_session(connection, view, device, item.session_id, main=False)
    except HubError:
        return None
    found = connection.execute(
        "SELECT task_id FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s AND session_id = %s",
        (session.wg_id, item.epoch, item.tag, session.session_id),
    ).fetchone()
    return None if found is None else (session.org_id, session.wg_id, cast(UUID, found[0]))


def _record(connection: Connection, device: UUID, item: Item, scope: tuple[UUID, UUID, UUID], now: datetime) -> bool:
    """Store the item's outcome on its link (the task is locked); audited when it changed (module docstring). True
    when it changed."""
    org_id, wg_id, task_id = scope
    final = item.outcome in FINAL_OUTCOMES
    changed = connection.execute(
        "UPDATE hub.pr_link SET outcome = %s, outcome_at = %s, outcome_seen_at = %s"
        " WHERE wg_id = %s AND epoch = %s AND tag = %s AND outcome IS DISTINCT FROM %s RETURNING tag",
        (
            item.outcome if final else None,
            item.at if final else None,
            now if final else None,
            wg_id,
            item.epoch,
            item.tag,
            item.outcome if final else None,
        ),
    ).fetchone()
    if changed is None:
        return False
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="device",
            actor_id=device,
            action=OUTCOME_AUDIT,
            result="ok",
            org_id=org_id,
            wg_id=wg_id,
            task_id=task_id,
            session_id=UUID(item.session_id),
            device_id=device,
            target_kind="pr_link",
            target_id=item.tag,
            detail={"epoch": item.epoch, "outcome": item.outcome},
        ),
    )
    return True


def _reopened_at(connection: Connection, task_id: UUID) -> datetime | None:
    """The newest time the task left `closed` (a prompt or its status reopened it), None when it never did."""
    found = connection.execute(
        "SELECT max(t.at) FROM hub.task_transition t JOIN hub.task_transition p"
        " ON p.task_id = t.task_id AND p.seq = t.seq - 1 WHERE t.task_id = %s AND p.state = 'closed'"
        " AND t.state <> 'closed'",
        (task_id,),
    ).fetchone()
    return None if found is None else cast(datetime | None, found[0])


def _busy(connection: Connection, task: TaskRow) -> bool:
    """An agent works on the task or somebody is asked (the rule's step 3)."""
    category = connection.execute("SELECT category FROM hub.task_attention WHERE task_id = %s", (task.id,)).fetchone()
    if category is None or category[0] not in NO_AGENT:
        return True
    running = connection.execute(
        "SELECT 1 FROM hub.session WHERE task_id = %s AND state = ANY(%s) LIMIT 1", (task.id, list(RUNNING))
    ).fetchone()
    return running is not None


def _pulls(connection: Connection, task_id: UUID) -> list[tuple[Any, ...]]:
    """The pull requests the task opened: `(epoch, tag, outcome, outcome_at, outcome_seen_at)` oldest first."""
    return connection.execute(
        "SELECT epoch, tag, outcome, outcome_at, outcome_seen_at FROM hub.pr_link"
        ' WHERE task_id = %s AND session_id IS NOT NULL ORDER BY created_at, epoch, tag COLLATE "C"',
        (task_id,),
    ).fetchall()


def complete_if_done(connection: Connection, task_id: UUID, now: datetime, effects: Effects) -> Verdict:
    """Apply the rule to one task and book it as completed when it holds (module docstring)."""
    task = cast(TaskRow, lock_task(connection, task_id))
    if task.state == CLOSED:
        return Verdict(ALREADY_CLOSED)
    pulls = _pulls(connection, task.id)
    if not pulls or any(row[2] not in FINAL_OUTCOMES for row in pulls):
        return Verdict(OPEN, PULLS_OPEN)
    attention_store.refresh(connection, task.id, now, effects)
    if _busy(connection, task):
        return Verdict(OPEN, AGENT)
    reopened = _reopened_at(connection, task.id)
    if reopened is not None and max(row[4] for row in pulls) <= reopened:
        return Verdict(OPEN, REOPENED)
    from agent_hub.tasks.service import stop_sessions  # noqa: PLC0415 - the service is the tasks area's writer

    closed = close_task(connection, task, now, HUB, effects)
    stop_sessions(connection, closed, now, HUB, effects)
    last = max(pulls, key=lambda row: (row[3], row[4]))
    detail = {
        "by": "system",
        "reason": REASON,
        "pulls": len(pulls),
        "epoch": last[0],
        "tag": last[1],
        "outcome": last[2],
        "at": format_time(last[3]),
    }
    audit(connection, HUB, "task.close", closed, now, detail=detail)
    effects.org_frame(closed.org_id, "task", rows.task_json(connection, task.id) or {})
    return Verdict(COMPLETED)


def report(
    connection: Connection, view: DeviceView, device: UUID, items: Sequence[Item], *, now: datetime, effects: Effects
) -> dict[str, Any]:
    """`POST /v1/device/pr-outcomes` in one transaction (module docstring)."""
    scopes = [_link(connection, view, device, item) for item in items]
    tasks = sorted({scope[2] for scope in scopes if scope is not None})
    moved: set[UUID] = set()
    for task_id in tasks:  # one lock order for every request: by task ID
        lock_task(connection, task_id)
        for item, scope in zip(items, scopes, strict=True):
            if scope is not None and scope[2] == task_id and _record(connection, device, item, scope, now):
                moved.add(task_id)
    verdicts = {task_id: complete_if_done(connection, task_id, now, effects) for task_id in tasks}
    for task_id in sorted(moved):  # a closed link may bring the "no PR" mark back (DRAFT-PR); a completed task framed
        if verdicts[task_id].state != COMPLETED:
            mark_frame(connection, effects, task_id)
    if not any(verdict.state == COMPLETED for verdict in verdicts.values()):
        unchanged()
    answers = []
    for item, scope in zip(items, scopes, strict=True):
        answer: dict[str, Any] = {"epoch": item.epoch, "tag": item.tag, "found": scope is not None}
        if scope is not None:
            answer["task"] = verdicts[scope[2]].json(scope[2])
        answers.append(answer)
    return {"items": answers}
