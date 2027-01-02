"""After-commit notification work on internal signals (ADR-027 section 4, 03-api.md section 4.9, ADR-020).

- `event.appended` (events) of a `whiteboard.entry` with `notify` 1: the `notification` frames of the rows the storing
  transaction wrote and the `ping` hints to the devices of the pinged sessions;
- `event.appended` of a task-level `whiteboard.entry`: the `notification` frames of the `task.reply` rows the storing
  transaction wrote (with `notify` 0) and the `ping` hint to the device of the session that captured the task with
  `person.request` (ADR-351);
- `task.state` (sessions): `task.idle` / `task.failed` to the owner; `closed`: `task.reply` (ADR-351);
- `attention.rested` (attention, ADR-4783): `task.idle` to the owner of a task whose wait ended without a turn;
- `task.attention` (attention, KOR-39): `task.attention` to the owner; `operator.request` to the operators and
  `device.needed` to the admins (ADR-079);
- `invite.accepted` (invites): `invite.accepted` to the inviting admin;
- `notification.written` (models): the `notification` frame and the push of a row the access decision of a placement,
  a new child or a runner that starts to obey wrote (`model.access_none`, `model.switched`);
- `device.presence` (stream) with `online` 0: `prompt.waiting_for_device` to the authors of the prompts still pending
  at that device (`agent_hub.sessions.prompts.device_pending`), unless it is online again by the time the work runs or
  was retired: a retired device never returns, and the failover moves its tasks or ends their sessions (ADR-5845).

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

The model access decisions made again (`agent_hub.models.pending`) have a thread of their own (`LANES`, `DECISIONS`), so
many of them hold up no notification. The first decision of a subagent is on neither thread (#4724). The work of one
lane runs in the order it was queued; two lanes do not wait for each other. What has to come after the work that waits
now, with what that work still queues to go on, is queued with `queue_last`: once for all that ask meanwhile, and never
put off by work that arrives later.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from threading import local as thread_state
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.jobs.turns import HOLDING_MS, REFUSED, WAITS_MS
from agent_hub.notifications import pings, rules
from agent_hub.sessions import prompts
from agent_hub.stream import presence
from agent_hub.stream.publish import hint

LOG = logging.getLogger("agent_hub.notifications")
_context: dict[str, Any] = {}
NOTIFICATIONS, DECISIONS = "notifications", "access-decisions"
_notifier = ThreadPoolExecutor(max_workers=1, thread_name_prefix=NOTIFICATIONS)
_decisions = ThreadPoolExecutor(max_workers=1, thread_name_prefix=DECISIONS)
LANES: Mapping[str, ThreadPoolExecutor] = {NOTIFICATIONS: _notifier, DECISIONS: _decisions}
"""One thread per lane (module docstring), for the life of the process."""
Work = Callable[[Any], None]
LAPS_MAX = 5
"""How often a piece of `queue_last` goes once more behind what waits, because work of its lane that had begun queued a
further piece to go on. Then it runs, and once more after that piece: a drain that always goes on never holds it off."""


@dataclass
class _Last:
    """A piece of `queue_last` that has not begun."""

    behind: int
    """The newest piece of `queue` of the lane when it was asked for last: a run before that one began is not enough."""
    laps: int = 0


_lock = threading.Lock()
"""Guards what is queued: `_pending`, `_queued`, `_begun`, `_further` and `_last`."""
_pending: list[Future[None]] = []
_queued: dict[str, int] = dict.fromkeys(LANES, 0)
"""Per lane how many pieces of `queue` there were: the number of the newest one."""
_begun: dict[str, int] = dict.fromkeys(LANES, 0)
"""Per lane how many of them began, always in their order: the number of the newest one that did."""
_further: dict[str, int] = dict.fromkeys(LANES, 0)
"""Per lane the number of the newest piece that a piece of the same lane queued while it ran, to go on."""
_last: dict[tuple[str, Work], _Last] = {}
"""The pieces of `queue_last` that have not begun, each of them queued exactly once."""
_running = thread_state()
"""`lane`: the lane whose piece of `queue` this thread runs."""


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


def _submit(lane: str, step: Callable[[str, Work], None], work: Work) -> None:
    """Hand one piece of work to the lane's thread, under `_lock`. That thread carries no context: its statements count
    under `signal <lane>` (http.timing)."""
    _pending[:] = [future for future in _pending if not future.done()]
    _pending.append(LANES[lane].submit(timing.owned("signal", lane, step), lane, work))


def _run_next(lane: str, work: Work) -> None:
    with _lock:
        _begun[lane] += 1
    _running.lane = lane
    try:
        run(work)
    finally:
        _running.lane = None


def _run_last(lane: str, work: Work) -> None:
    """A piece of `queue_last` at its turn: everything that waited when it was queued has ended, for the lane has one
    thread. Once more behind what waits now while that work goes on (`LAPS_MAX`), else now. When a piece it has to
    follow still waits then, it is queued again and runs a second time after that one."""
    with _lock:
        last, begun = _last.pop((lane, work)), _begun[lane]
        goes_on = _further[lane] > begun
        if goes_on and last.laps < LAPS_MAX:
            _last[lane, work] = _Last(last.behind, last.laps + 1)
            _submit(lane, _run_last, work)
            return
        if goes_on or last.behind > begun:
            _last[lane, work] = _Last(last.behind)
            _submit(lane, _run_last, work)
    run(work)


def _queue(work: Work, lane: str = NOTIFICATIONS) -> bool:
    if _context.get("hub") is None:
        return False
    with _lock:
        _submit(lane, _run_next, work)
        _queued[lane] += 1
        if getattr(_running, "lane", None) == lane:
            _further[lane] = _queued[lane]
    return True


def queue(work: Work, lane: str = NOTIFICATIONS) -> bool:
    """Queue a piece of after-commit work of another area with the bound context (the watchers of ADR-906 section 9,
    `agent_hub.watchers.signals`): it runs after the work queued before it on the same lane (module docstring). False
    when no context is bound and nothing was queued, for a caller that keeps what is pending
    (`agent_hub.sessions.signals`)."""
    return _queue(work, lane)


def queue_last(work: Work, lane: str = NOTIFICATIONS) -> bool:
    """Queue `work` behind everything that waits on the lane now. What arrives later never puts it off; only a drain
    that goes on in several pieces ends first, for at most `LAPS_MAX` rounds of the lane. It waits once at a time: of
    the calls while the same function waits for its turn, one more run follows for all that came behind further work,
    and a call after it began queues it again. So a run always begins after the work that waited at a call. False as
    `queue`."""
    if _context.get("hub") is None:
        return False
    with _lock:
        waiting = _last.get((lane, work))
        if waiting is None:
            _submit(lane, _run_last, work)
            _last[lane, work] = _Last(_queued[lane])
        else:
            waiting.behind = _queued[lane]
    return True


def wait() -> None:
    """Wait until every queued piece of work has run."""
    while True:
        with _lock:
            if not _pending:
                return
            future = _pending.pop(0)
        future.result()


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


def _decided(rule: Callable[[Any, Any, int], list[rules.Notification]], refused: int = 0) -> Work:
    """`_rows` of a rule that waits for locks, each for at most the milliseconds of its last argument. After a refused
    wait the rule runs again, behind the work that waits now and with a longer wait, until it gets its turn. No wait is
    longer than `HOLDING_MS`, so a held lock keeps the lane from its other work for a moment only."""

    def work(context: Any) -> None:
        wait_ms = min(WAITS_MS[min(refused, len(WAITS_MS) - 1)], HOLDING_MS)
        try:
            with transaction(context.pool) as connection:
                rows = rule(connection, context.clock(), wait_ms)
        except REFUSED:
            _queue(_decided(rule, refused + 1))
            return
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
    _queue(_decided(lambda connection, _now, wait_ms: rules.task_rule(connection, task, state, wait_ms)))


def on_rested(_name: str, ids: Mapping[str, Any]) -> None:
    """`attention.rested` (`task_id`): what the end of its last turn did not tell while the task waited."""
    task = ids["task_id"]
    _queue(_decided(lambda connection, _now, wait_ms: rules.task_rule(connection, task, "idle", wait_ms)))


def on_task_attention(_name: str, ids: Mapping[str, Any]) -> None:
    """`task.attention` (`task_id`, `category`, `reason`, `seq`, `task_state`, ...)."""
    occasion = rules.Occasion(
        task_id=ids["task_id"],
        category=str(ids["category"]),
        reason=str(ids["reason"]),
        seq=int(ids["seq"]),
        task_state=str(ids["task_state"]),
    )
    _queue(_decided(lambda connection, now, wait_ms: rules.attention_rule(connection, occasion, now, wait_ms)))
    _queue(_decided(lambda connection, now, wait_ms: rules.request_rule(connection, occasion, now, wait_ms)))


def on_invite_accepted(_name: str, ids: Mapping[str, Any]) -> None:
    """`invite.accepted` (`org_id`, `invite_id`, `subject_id`)."""
    org, invite, subject = ids["org_id"], ids["invite_id"], ids["subject_id"]
    _queue(_rows(lambda connection, now: rules.invite_rule(connection, org, invite, subject, now)))


def _returns(connection: Any, device: UUID) -> bool:
    """The device may come back: it was not retired."""
    query = "SELECT 1 FROM hub.device WHERE id = %s AND retired_at IS NOT NULL"
    return connection.execute(query, (device,)).fetchone() is None


def _offline(device: UUID) -> Work:
    def work(context: Any) -> None:
        rows: list[rules.Notification] = []
        with transaction(context.pool) as connection:
            now = context.clock()
            online = presence.is_online(connection, device, now, context.config.device_online_seconds)
            if not online and _returns(connection, device):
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
    "attention.rested": [on_rested],
    "task.attention": [on_task_attention],
    "invite.accepted": [on_invite_accepted],
    "device.presence": [on_presence],
}
