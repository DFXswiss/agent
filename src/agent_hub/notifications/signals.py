"""After-commit notification work on internal signals (ADR-027 section 4, 03-api.md section 4.9, ADR-020).

- `event.appended` (events) of a `whiteboard.entry` with `notify` 1: the `notification` frames of the rows the storing
  transaction wrote and the `ping` hints to the devices of the pinged sessions;
- `event.appended` of a task-level `whiteboard.entry`: the `notification` frames of the `task.reply` rows the storing
  transaction wrote (with `notify` 0) and the `ping` hint to the device of the session that captured the task with
  `person.request` (ADR-351);
- `task.state` (sessions): `task.idle` / `task.failed` to the owner; `closed`: `task.reply` (ADR-351);
- `task.attention` (attention, KOR-39): `task.attention` to the owner; `operator.request` to the operators and
  `device.needed` to the admins (ADR-079);
- `invite.accepted` (invites): `invite.accepted` to the inviting admin;
- `notification.written` (models): the `notification` frame and the push of a row the access decision of a placement,
  a new child or a runner that starts to obey wrote (`model.access_none`, `model.switched`);
- `device.presence` (stream) with `online` 0: `prompt.waiting_for_device` to the authors of the prompts still pending
  at that device (`agent_hub.sessions.prompts.device_pending`), unless it is online again by the time the work runs.

Owed rotations (`log.appended`, `device.decertified`) no longer notify anybody: the admins' browsers run them silently
(KOR-34, ADR-058 section 3).

Signals carry identifiers only and no app context: like the other areas' subscribers, these read and write with the
pool of a bound hub context and do nothing before one is bound. A process that runs its jobs binds it at its start,
before its live service takes the first device (`agent_hub.app._live_started`, ADR-4581: the signal of a device that
connects right after the start finds its subscribers at work), and the job `notifications.bind_context`
(`agent_hub.notifications.jobs`) binds the same context again later. A subscriber only queues the work on one
background thread (the emitter may run on the event loop); a failure there is logged and never reaches the emitter.
Rows are written in their own transaction, frames and hints are published after it committed. `wait` drains the queue
(tests, shutdown).

The model access decisions (`agent_hub.models.pending`) have two threads of their own (`LANES`): the first decisions of
subagents (`CHILDREN`), and every decision made again (`DECISIONS`). Many decisions made again hold up neither the start
of a subagent nor a notification. The work of one lane runs in the order it was queued; two lanes do not wait for each
other.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.notifications import pings, rules
from agent_hub.sessions import prompts
from agent_hub.stream import presence
from agent_hub.stream.publish import hint

LOG = logging.getLogger("agent_hub.notifications")
_context: dict[str, Any] = {}
NOTIFICATIONS, CHILDREN, DECISIONS = "notifications", "access-children", "access-decisions"
_notifier = ThreadPoolExecutor(max_workers=1, thread_name_prefix=NOTIFICATIONS)
_children = ThreadPoolExecutor(max_workers=1, thread_name_prefix=CHILDREN)
_decisions = ThreadPoolExecutor(max_workers=1, thread_name_prefix=DECISIONS)
LANES: Mapping[str, ThreadPoolExecutor] = {NOTIFICATIONS: _notifier, CHILDREN: _children, DECISIONS: _decisions}
"""One thread per lane (module docstring), for the life of the process."""
_pending: list[Future[None]] = []
Work = Callable[[Any], None]


def bind(context: Any) -> None:
    """Remember the hub context whose pool the subscribers use."""
    _context["hub"] = context


def run(work: Work) -> None:
    """Run one piece of work with the bound context (logged on failure)."""
    context = _context.get("hub")
    if context is None or context.pool.closed:
        return
    try:
        work(context)
    except Exception:
        LOG.error("notification work failed", exc_info=True)


def _queue(work: Work, lane: str = NOTIFICATIONS) -> bool:
    if _context.get("hub") is None:
        return False
    _pending[:] = [future for future in _pending if not future.done()]
    # the lane's thread carries no context: its statements count under `signal <lane>` (http.timing)
    _pending.append(LANES[lane].submit(timing.owned("signal", lane, run), work))
    return True


def queue(work: Work, lane: str = NOTIFICATIONS) -> bool:
    """Queue a piece of after-commit work of another area with the bound context (the watchers of ADR-906 section 9,
    `agent_hub.watchers.signals`): it runs after the work queued before it on the same lane (module docstring). False
    when no context is bound and nothing was queued, for a caller that keeps what is pending
    (`agent_hub.sessions.signals`)."""
    return _queue(work, lane)


def wait() -> None:
    """Wait until every queued piece of work has run."""
    while _pending:
        _pending.pop(0).result()


def _whiteboard(entry_id: UUID, event_id: UUID) -> Work:
    def work(context: Any) -> None:
        with transaction(context.pool) as connection:
            created = connection.execute(
                "SELECT 1 FROM hub.whiteboard_entry WHERE id = %s AND created_event_id = %s", (entry_id, event_id)
            ).fetchone()
            if created is None:  # a later event with a known entry ID: it notified nobody
                return
            rows = rules.whiteboard_rows(connection, entry_id)
            hints = pings.ping_hints(connection, entry_id)
        rules.publish_rows(rows, context.pool)
        for device, body in hints:
            hint(device, "ping", body)

    return work


def _rows(produce: Callable[[Any, Any], list[rules.Notification]]) -> Work:
    def work(context: Any) -> None:
        with transaction(context.pool) as connection:
            rows = produce(connection, context.clock())
        rules.publish_rows(rows, context.pool)

    return work


def _reply(ref: str, rows_of: Callable[[Any], list[rules.Notification]]) -> Work:
    """The `task.reply` rows of `rows_of` and the hints to the session that captured the task (ADR-351)."""

    def work(context: Any) -> None:
        with transaction(context.pool) as connection:
            rows = rows_of(connection)
            hints = pings.asker_hints(connection, ref)
        rules.publish_rows(rows, context.pool)
        for device, body in hints:
            hint(device, "ping", body)

    return work


def on_event(_name: str, ids: Mapping[str, Any]) -> None:
    """`event.appended`: the live part of a notified whiteboard entry, and of the `task.reply` rows and the asking
    session's ping of a task-level entry (ADR-351)."""
    if ids["kind"] != rules.WHITEBOARD:
        return
    if ids["notify"] == 1:
        _queue(_whiteboard(UUID(ids["ref"]), ids["event_id"]))
    if "task_id" in ids:
        entry, broadcast = UUID(ids["ref"]), ids["notify"] == 1

        def rows_of(connection: Any) -> list[rules.Notification]:
            return [] if broadcast else rules.reply_rows(connection, entry)

        _queue(_reply(str(entry), rows_of))


def on_task_state(_name: str, ids: Mapping[str, Any]) -> None:
    """`task.state` (`task_id`, `state`); `closed`: `task.reply` of a task assigned to another person and the asking
    session's ping (ADR-351)."""
    task, state = ids["task_id"], ids["state"]
    if state == "closed":
        _queue(_reply(str(task), lambda connection: rules.closed_rule(connection, task)))
        return
    _queue(_rows(lambda connection, _now: rules.task_rule(connection, task, state)))


def on_task_attention(_name: str, ids: Mapping[str, Any]) -> None:
    """`task.attention` (`task_id`, `category`, `reason`, `seq`, `task_state`, ...)."""
    occasion = rules.Occasion(
        task_id=ids["task_id"],
        category=str(ids["category"]),
        reason=str(ids["reason"]),
        seq=int(ids["seq"]),
        task_state=str(ids["task_state"]),
    )
    _queue(_rows(lambda connection, now: rules.attention_rule(connection, occasion, now)))
    _queue(_rows(lambda connection, now: rules.request_rule(connection, occasion, now)))


def on_invite_accepted(_name: str, ids: Mapping[str, Any]) -> None:
    """`invite.accepted` (`org_id`, `invite_id`, `subject_id`)."""
    org, invite, subject = ids["org_id"], ids["invite_id"], ids["subject_id"]
    _queue(_rows(lambda connection, now: rules.invite_rule(connection, org, invite, subject, now)))


def _offline(device: UUID) -> Work:
    def work(context: Any) -> None:
        rows: list[rules.Notification] = []
        with transaction(context.pool) as connection:
            now = context.clock()
            if not presence.is_online(connection, device, now, context.config.device_online_seconds):
                pending = prompts.device_pending(connection, device)
                rows = rules.waiting_rule(connection, pending, now)
        rules.publish_rows(rows, context.pool)

    return work


def on_presence(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.presence` (`device_id`, `online`): the prompts waiting at a device that went offline."""
    if ids["online"] == 0:
        _queue(_offline(ids["device_id"]))


def on_written(_name: str, ids: Mapping[str, Any]) -> None:
    """`notification.written` (`notification_id`): a row a committed transaction wrote for a caller without a list of
    its own (the access decision of a placement or a new child, `agent_hub.models.access.decide`), published now."""
    notification = UUID(str(ids["notification_id"]))
    _queue(_rows(lambda connection, _now: rules.written_row(connection, notification)))


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    rules.WRITTEN: [on_written],
    "event.appended": [on_event],
    "task.state": [on_task_state],
    "task.attention": [on_task_attention],
    "invite.accepted": [on_invite_accepted],
    "device.presence": [on_presence],
}
