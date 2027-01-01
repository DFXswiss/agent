"""The release mark of a main session (ADR-631 sections 2, 3, 5 and 6).

**The mark `release_requested`** (`request`): the hub time of the request, the target with room the hub chose, `cut`
and - with a cut - the queue prompt to deliver again (`prompt_event_id`), and the task's need at the request
(`release_need_mib`, booked on the target, `agent_hub.capacity.room`), on the session row; not a state, the session
keeps its state. The mark is **open** until it is cleared: by the device's `busy`, by no answer within
`RELEASE_TIMEOUT` plus `DELIVERY_WINDOW` (`expire`), or by the end of the session, which
`agent_hub.sessions.prompts.carry_over` handles like every end (it creates the next session on the stored target,
unless a person asked to stop the session). While
it is open and the device has not answered, the device state lists `release: {reason, within_s, cut,
prompt_event_id?}` with the session (`listing`). A request starts no cooldown: only a move does (`task.moved_at`,
written by `carry_over`), never `busy` or a timeout. A session that answered `busy` between its turns is left alone
for a while all the same - `BUSY_WAIT` by the job on a short device, `MOVE_COOLDOWN` by the balancing step -, since what
kept it (files git does not hold, a subagent's files, a terminal) seldom goes within a round and every request holds its
prompts back and costs the device a checkpoint.

**Held back** (`held`, `moving`): while the mark is open on a session that has not begun to end, and while the session
is `stopping` with reason `device_short` and no person asked to stop it (`PERSON_STOP_SQL`), the hub routes new prompts
to it as today but lists none of them to the device and creates no session for them
(`agent_hub.tasks.service.add_prompt`); the end creates the next session with all of them. After a person's stop the end
creates none (`prompts.carry_over`), so a prompt then is not held back: it creates the next main session at once, as
for every ending session. A new operation of the task's sessions fails its registration call with
`503 unavailable`,
`detail.reason` `device_short` and `Retry-After` (`refuse_operation`, called by `agent_hub.operations.register` under
`AUDIT_LOCK` and the task lock): the transaction rolls back, so no `rejected` operation and no params event is stored,
the bound never counts it, and the runner registers it again later.

**No gate** (ADR-1284, the owner's rule of 2026-12-15 that a bug fix never sits behind a switch): the former hub switch
`AGENT_HUB_CAPACITY_MOVE` is gone. Marks of ADR-631 are always requested (`agent_hub.capacity.rebalance`) and listed to
the device (`listing`, called by `agent_hub.sessions.device_state`), prompts are held back for an open mark (`held`,
`HELD_SQL`) and operations refused (`refuse_operation`), like the marks of the queue rule of ADR-953
(`agent_hub.capacity.stuck`).

**The answer** (`settle`, outbox item `session_release`): the first answer of a request is recorded (`release_outcome`),
also when the mark was already cleared. A `cutting` names the cut turn's prompt, and the hub takes the cut and the
prompt from it, not from its mark (`prompts.record_cut`; the device's `stopped`/`device_short` end of a cut session
names both as well), so a cut answered after the timeout is still repeated, exactly once, by the end. `busy` clears an
open mark: the held-back prompts are listed to the device again (hint `reconcile`), the task's operations are
accepted again and the task stays; a `busy` to a cut sets `move_after_turn`, so the task moves right after its turn.
`releasing` and `cutting` keep the mark until the end.

**The history** (KONZEPT E-66, the hub does not delete): the `release_*` columns hold only the newest request, which
the next request of the session replaces. Every request, answer, cut and clearing is kept for good as a row of
`hub.session_release` [AO] with the mark as it is after the change (`prompts.release_history`).

**What keeps a task on its device** (sections 2 and 5, as far as the hub knows it): `bound_to_device` (a
dedicated Mac, the main orchestrator's session; a device chosen by hand no longer binds, rule E-78) and `busy` (a
subagent's turn runs, a child of the task on another device works, has a running job or a routed instruction not
yet accepted, or has not ended and worked there, so it may hold files git does not - `remote_child_busy` -, an
operation is `accepted` or `executing`, a mark is open). The device checks the rest when it decides (05-runner.md,
ADR-631 section 3 step 2).

**The hub's pre-filter of a cut** (`cut_prompt`, section 6 step 2). It is not the guarantee of the bound: an operation
is registered by a direct call while the transition to `working` reaches the hub through the device's outbox, so an
operation requested right after the turn began can be registered before the hub records the delivery and pass this
check. The device's check by its own journal order is what guarantees the bound: it answers `busy` to such a cut,
and the task then moves after its turn (`settle`, `move_after_turn`). The check (no clocks of two machines are
compared): the turn
began when the hub recorded the delivery of the prompt that started it - the hub time (`received_at`) of the main
session's newest `working` transition, which must have been started by a queue prompt (not `platform_prompt` or
`typed_prompt`) that the routing counts as delivered by that very step (`_turn_prompt`: since the hub matches steps
by time, `prompts.delivered_count`, a counted step may deliver nothing, and the newest delivered prompt is then the one
of an earlier, finished turn: no cut); no other session of the task has a turn running and no child on
another device is busy (`remote_child_busy`); and no operation of any session of the task was registered since then
(the hub time of its decision, `decided_at`) whose class (`contracts/ops/classes.json`,
`agent_hub.profiles.model.CLASSES`) is not `read`, in any state but `rejected` and `denied` - except the newest
`workvm.request` or `browser.open` of the main session that has not ended (the start that waits).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import hosted
from agent_hub.audit.chain import try_audit_lock
from agent_hub.crypto.encoding import format_time
from agent_hub.db import kept
from agent_hub.db.arrays import uuid_array
from agent_hub.errors import HubError
from agent_hub.outbox.base import ItemContext, moment, session_on_device
from agent_hub.outbox.bodies import SessionReleaseBody
from agent_hub.profiles.model import CLASSES
from agent_hub.sessions import prompts
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, TaskRow, lock_task, refresh_task

Connection = psycopg.Connection[Any]
REASON = prompts.MOVE_REASON
"""The reason of a move (`contracts/common.json#/$defs/move_reason`) and of the end of a released session."""
RELEASE_TIMEOUT = 60
"""`within_s` of a release request: the seconds after the device read it within which it may answer (section 3)."""
DELIVERY_WINDOW = 60
"""What the hub waits beyond `RELEASE_TIMEOUT` before it clears an unanswered mark: the outbox's delivery and the
device's reconcile of 30 s when the hint was lost (section 3 step 5)."""
MOVE_COOLDOWN = prompts.MOVE_COOLDOWN
"""The job does not move a task between its turns again within this time of its newest move (section 2):
`task.moved_at`, written with the audit row `task.moved` (`prompts.moved_row`) at the end of a released session -
to the device its next session is placed on, or without one to the stored target - or, without both, by the next
follow-up within this time that places the new main session elsewhere. A request answered `busy` or not answered
starts no cooldown (`BUSY_WAIT`; the balancing step alone waits this long after a `busy`, `balance.IDLE_SQL`), and a
task that waits for its move after a turn (`move_after_turn`) is asked without it."""
BUSY_WAIT = timedelta(minutes=5)
"""How long the job leaves a waiting session of a short device alone after its answer `busy` (`RESTS_SQL`): a prompt,
the end of a turn with `move_after_turn` and a waiting work start ask without it."""
RETRY_AFTER_SECONDS = 15
"""The `Retry-After` of a refused operation while its task moves (one round of the job)."""
RECONCILE_HINT = "reconcile"
TURN_STATES = ("working", "resuming")
"""States of a session whose turn runs."""
STARTS = ("workvm.request", "browser.open")
"""The operations whose start may wait in the device's VM queue (section 6)."""
REFUSED = ("rejected", "denied")
"""Operation states refused before any effect (section 6 step 2)."""
OPEN_SQL = "(s.release_requested_at IS NOT NULL AND s.release_closed_at IS NULL)"
"""SQL over `hub.session s`: the mark is open."""
RESTS_SQL = "(s.release_outcome IS NOT DISTINCT FROM 'busy' AND s.release_closed_at > %s)"
"""SQL over `hub.session s` (parameter: now less `BUSY_WAIT`): the session's newest request was answered `busy` since;
the time counts from the answer, which clears the mark (`settle`), not from the request."""
STOPPING_SHORT_SQL = f"(s.state = 'stopping' AND s.state_reason = '{REASON}')"
"""SQL over `hub.session s`: the device ends the session for a move."""
PERSON_STOP_SQL = (
    "EXISTS (SELECT 1 FROM hub.audit a WHERE a.session_id = s.id AND a.action = 'session.control'"
    " AND a.detail->>'action' = 'stop')"
)
"""SQL over `hub.session s`: a person asked to stop the session (`session.control` `stop`, the guard of
`prompts.carry_over`)."""
OPEN_HELD_SQL = f"({OPEN_SQL} AND s.state NOT IN ('stopping', 'stopped', 'failed'))"
"""SQL over `hub.session s`: the mark is open on a session that has not begun to end."""
ENDING_HELD_SQL = f"({STOPPING_SHORT_SQL} AND NOT {PERSON_STOP_SQL})"
"""SQL over `hub.session s`: the device ends the session for a move and no person asked to stop it, so its end
creates the next session (module docstring)."""
HELD_SQL = f"({OPEN_HELD_SQL} OR {ENDING_HELD_SQL})"
"""SQL over `hub.session s`: the hub holds back the session's prompts and its task's operations (module docstring)."""


@dataclass(frozen=True)
class Mark:
    """The release mark of a session (`release_*` columns)."""

    requested_at: datetime | None
    closed_at: datetime | None
    target: str | None
    cut: bool
    prompt_event_id: str | None
    outcome: str | None

    @property
    def open(self) -> bool:
        return self.requested_at is not None and self.closed_at is None


def mark_of(connection: Connection, session_id: UUID | str) -> Mark:
    """The mark of an existing session."""
    row = cast(
        tuple[Any, ...],
        connection.execute(
            "SELECT release_requested_at, release_closed_at, release_target, COALESCE(release_cut, false),"
            " release_event_id, release_outcome FROM hub.session WHERE id = %s",
            (session_id,),
        ).fetchone(),
    )
    text = [None if value is None else str(value) for value in (row[2], row[4])]
    return Mark(row[0], row[1], text[0], bool(row[3]), text[1], row[5])


def request(
    connection: Connection,
    target: str,
    now: datetime,
    effects: Effects,
    *,
    session_id: UUID | str,
    device_id: UUID | str,
    task_id: UUID | str,
    need_mib: int,
    prompt_event_id: str | None = None,
) -> None:
    """Set the mark with the target on the locked main session of the task on the device (module docstring; a cut
    with `prompt_event_id`) and tell the device. `need_mib` is the task's need the room was judged with
    (`room.Plan.need_mib`): it stays booked on the target while the mark is open and for the next session until it
    has a VM (`room.need_mib`), also after the device withdrew the waiting start at a cut."""
    connection.execute(
        "UPDATE hub.session SET release_requested_at = %s, release_closed_at = NULL, release_target = %s,"
        " release_cut = %s, release_event_id = %s, release_outcome = NULL, release_need_mib = %s WHERE id = %s",
        (now, target, prompt_event_id is not None, prompt_event_id, need_mib, session_id),
    )
    prompts.release_history(connection, session_id, "requested", now)
    connection.execute("UPDATE hub.task SET move_after_turn = NULL WHERE id = %s", (task_id,))
    effects.hint(device_id, RECONCILE_HINT, {})


def close(connection: Connection, session_id: UUID | str, now: datetime) -> bool:
    """Clear an open mark, kept in the history (`prompts.release_history`); whether one was open."""
    found = connection.execute(
        "UPDATE hub.session s SET release_closed_at = %s WHERE s.id = %s AND " + OPEN_SQL + " RETURNING s.id",
        (now, session_id),
    ).fetchone()
    if found is None:
        return False
    prompts.release_history(connection, session_id, "closed", now)
    return True


QUEUE_WAIT = "task.queue_wait"
"""The audit row of a task whose work VM start is stuck (waited 600 s, before the runner's time-out of 900 s) (ADR-953,
`agent_hub.capacity.stuck`); with `outcome` `moving` it names the release request the hub asked for that reason."""
QUEUE_MARK_SQL = (
    "EXISTS (SELECT 1 FROM hub.audit a WHERE a.session_id = s.id AND a.action = 'task.queue_wait'"
    " AND a.detail->>'outcome' = 'moving' AND a.at >= date_trunc('milliseconds', s.release_requested_at))"
)
"""SQL over `hub.session s`: the open mark was requested by the queue rule of ADR-953 (its audit row `task.queue_wait`
with `outcome` `moving` at the request)."""
QUEUE_FLAG_SQL = (
    "(t.move_after_turn IS NOT NULL AND EXISTS (SELECT 1 FROM hub.audit a WHERE a.task_id = t.id"
    " AND a.session_id = s.id AND a.action = 'task.queue_wait' AND a.detail->>'outcome' = 'held'"
    " AND a.at = date_trunc('milliseconds', t.move_after_turn)))"
)
"""SQL over `hub.task t` and its main session `hub.session s`: `move_after_turn` was set by the queue rule of ADR-953
on this session (a turn it could not cut): its audit row `task.queue_wait` `held` of the session was written in the
same step at exactly the flag's time (`agent_hub.capacity.stuck.consider`, the same `now` as `rebalance._cut`'s
`COALESCE`), so no later `held` row of another reason claims a flag of ADR-631. Such a flag never lifts the job's
cooldown (`rebalance._locked`); the end of the turn it was set in moves the task (`QUEUE_FLAG_CURRENT_SQL`,
`rebalance.prepare_after_turn`)."""
QUEUE_FLAG_CURRENT_SQL = (
    "(t.move_after_turn >= (SELECT max(x.received_at) FROM hub.session_transition x WHERE x.session_id = s.id"
    " AND x.state = 'working'))"
)
"""SQL over `hub.task t` and `hub.session s`: the flag was set during the session's newest turn (at or after the hub
time of its newest `working`): a flag of the queue rule is honoured only at the end of that turn; one left from an
earlier turn (the turn ended without the after-turn path, or the race where the end read the task before the rule
committed the flag) is cleared there and moves nothing."""
UNANSWERED_QUEUE_SQL = (
    "(s.release_requested_at > %(since)s AND s.release_closed_at IS NOT NULL AND s.release_outcome IS NULL"
    f" AND {QUEUE_MARK_SQL})"
)
"""SQL over `hub.session s` (parameter `since`): a mark of the queue rule requested after `since` was cleared without
an answer (`expire`: a runner that does not answer `queue_move`, ADR-953): the rule asks for that session no more
within `MOVE_COOLDOWN` (`agent_hub.capacity.stuck.consider`, outcome `held`)."""


def listing_read(session_ids: list[str]) -> kept.Read:
    """The read of `listing`."""
    return kept.Read(
        "SELECT s.id, s.release_cut, s.release_event_id, s.release_requested_at FROM hub.session s"
        f" WHERE s.id = ANY(%s::uuid[]) AND {OPEN_SQL} AND s.release_outcome IS NULL"
        " AND s.state NOT IN ('stopping', 'stopped', 'failed')",
        (uuid_array(session_ids),),
    )


def listing(connection: Connection, session_ids: list[str]) -> dict[str, dict[str, Any]]:
    """The release request of each session among `session_ids` with an open, unanswered mark (`release` of the device
    state): `requested_at` is the hub time of the request, which tells one request of a session from the next."""
    found: dict[str, dict[str, Any]] = {}
    for session_id, cut, prompt, requested in kept.rows(connection, listing_read(session_ids)):
        item: dict[str, Any] = {
            "reason": REASON,
            "within_s": RELEASE_TIMEOUT,
            "cut": bool(cut),
            "requested_at": format_time(requested),
        }
        if prompt is not None:
            item["prompt_event_id"] = str(prompt)
        found[str(session_id)] = item
    return found


def held(connection: Connection, session_ids: list[str]) -> set[str]:
    """The sessions among `session_ids` whose prompts the hub holds back (module docstring, `HELD_SQL`)."""
    return {str(row[0]) for row in kept.rows(connection, held_read(session_ids))}


def held_read(session_ids: list[str]) -> kept.Read:
    """The read of `held`."""
    return kept.Read(
        f"SELECT s.id FROM hub.session s WHERE s.id = ANY(%s::uuid[]) AND {HELD_SQL}", (uuid_array(session_ids),)
    )


def moving(connection: Connection, task_id: UUID | str) -> bool:
    """A session of the task is held (`HELD_SQL`, module docstring): the task is moving."""
    row = connection.execute(
        f"SELECT EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = %s AND {HELD_SQL})", (task_id,)
    ).fetchone()
    return bool(cast(tuple[bool], row)[0])


def refuse_operation(connection: Connection, task_id: UUID | str) -> None:
    """`503 unavailable` (`detail.reason` `device_short`, `Retry-After`) for a new operation while its task moves; the
    caller holds the audit lock and the task (module docstring)."""
    if moving(connection, task_id):
        raise HubError("unavailable", detail={"reason": REASON}, headers={"Retry-After": str(RETRY_AFTER_SECONDS)})


def settle(item: ItemContext, body: SessionReleaseBody) -> None:
    """The device's answer `session_release` (module docstring): the session must run on the pushing device. The
    answer echoes the request's `requested_at` (its identity, as listed with millisecond precision): an answer to an
    earlier request of the session changes nothing (ADR-631 section 3)."""
    moment(body.at)
    answered = format_time(moment(body.requested_at))
    _org, _wg, task_id, session_id = session_on_device(item, body.session_id)
    task = cast(TaskRow, lock_task(item.connection, task_id))
    item.connection.execute("SELECT id FROM hub.session WHERE id = %s FOR NO KEY UPDATE", (session_id,))
    found = mark_of(item.connection, session_id)
    if found.requested_at is None or found.outcome is not None or format_time(found.requested_at) != answered:
        # no request, the request was answered already (an answer is sent once per request), or the answer belongs to
        # an earlier request
        return
    if body.prompt_event_id is not None:
        # the cut and its prompt come from the device's answer, not from the mark (ADR-631 section 3 step 4)
        prompts.record_cut(item.connection, session_id, body.prompt_event_id, item.now, kind="answered")
    else:
        item.connection.execute("UPDATE hub.session SET release_outcome = %s WHERE id = %s", (body.outcome, session_id))
        prompts.release_history(item.connection, session_id, "answered", item.now)
    if body.outcome != "busy" or not close(item.connection, session_id, item.now):
        return
    if found.cut:
        item.connection.execute("UPDATE hub.task SET move_after_turn = %s WHERE id = %s", (item.now, task.id))
        # a cut the queue rule of ADR-953 asked: the flag stays the rule's (`QUEUE_FLAG_SQL`; Review 1 of 557e54e7)
        from agent_hub.capacity import stuck  # noqa: PLC0415 - stuck imports this module

        stuck.busy_cut(item.connection, task, UUID(str(session_id)), str(item.device), item.now)
    item.effects.hint(item.device, RECONCILE_HINT, {})
    refresh_task(item.connection, task, item.now, HUB, item.effects)


def expire(connection: Connection, session_id: UUID, now: datetime, effects: Effects) -> bool:
    """Clear an unanswered mark after `RELEASE_TIMEOUT` plus `DELIVERY_WINDOW` (section 3 step 5): its held-back
    prompts are listed to the device again and the task stays. Lock order of `failover.sweep` with `SKIP LOCKED`, the
    audit lock without waiting (`audit.chain.try_audit_lock`, `AuditHeld`); whether it cleared the mark."""
    try_audit_lock(connection)
    found = connection.execute(
        "SELECT t.id, s.device_id FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s",
        (session_id,),
    ).fetchone()
    if found is None:
        return False
    task = connection.execute(
        "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s"
        " FOR NO KEY UPDATE SKIP LOCKED",
        (found[0],),
    ).fetchone()
    locked = connection.execute(
        f"SELECT s.id FROM hub.session s WHERE s.id = %s AND {OPEN_SQL} AND s.release_outcome IS NULL"
        f" AND NOT {STOPPING_SHORT_SQL} AND s.release_requested_at <= %s FOR NO KEY UPDATE OF s SKIP LOCKED",
        (session_id, now - timedelta(seconds=RELEASE_TIMEOUT + DELIVERY_WINDOW)),
    ).fetchone()
    if task is None or locked is None:
        return False
    close(connection, session_id, now)
    effects.hint(found[1], RECONCILE_HINT, {})
    refresh_task(connection, TaskRow(*task), now, HUB, effects)
    return True


def overdue(connection: Connection, now: datetime) -> list[UUID]:
    """The sessions whose unanswered mark is older than `RELEASE_TIMEOUT` plus `DELIVERY_WINDOW` (read without a lock;
    `expire` checks each again under the locks)."""
    return [
        UUID(str(row[0]))
        for row in connection.execute(
            f"SELECT s.id FROM hub.session s WHERE {OPEN_SQL} AND s.release_outcome IS NULL"
            f" AND NOT {STOPPING_SHORT_SQL} AND s.release_requested_at <= %s ORDER BY s.release_requested_at, s.id",
            (now - timedelta(seconds=RELEASE_TIMEOUT + DELIVERY_WINDOW),),
        ).fetchall()
    ]


def bound_to_device(connection: Connection, task_id: UUID | str, session_id: UUID | str) -> str | None:
    """Why the task stays on its device whatever happens (section 5), None when it may move: `mac` (a dedicated Mac: a
    succeeded `mac.request` without a later succeeded `mac.release`, ADR-325) or `orchestrator` (the hosted
    orchestrator's task, or a session with a main orchestrator that is not revoked). A device chosen for the task by
    hand binds nothing (rule E-78 point 6: no work hangs on a device); both bonds left are open deviations of E-78."""
    row = cast(
        tuple[bool, bool],
        connection.execute(
            "SELECT EXISTS (SELECT 1 FROM hub.operation r WHERE r.task_id = %s AND r.type = 'mac.request'"
            " AND r.state = 'succeeded' AND NOT EXISTS (SELECT 1 FROM hub.operation x WHERE x.task_id = r.task_id"
            " AND x.type = 'mac.release' AND x.state = 'succeeded' AND x.created_at >= r.created_at)),"
            " EXISTS (SELECT 1 FROM hub.agent a WHERE a.session_id = %s AND a.state <> 'revoked')",
            (task_id, session_id),
        ).fetchone(),
    )
    if row[0]:
        return "mac"
    if row[1] or hosted.is_hosted_task(connection, UUID(str(task_id))):
        return "orchestrator"
    return None


def remote_child_reported_busy(connection: Connection, task_id: UUID | str) -> bool:
    """What implementation step 4 (#675) knows of the task's children on another device (ADR-631 sections 2, 5 and
    7), from its rows: `agent_hub.operations.remote.busy` - a child on another device than its parent works, or has not
    ended and holds an instruction (`hub.child_prompt`) its device has neither accepted nor refused while its operation
    is live, or a job runs in one of its work VMs (`hub.child_jobs`, reported with the child's state, so it counts also
    while the child is `idle`). Imported here, not at the top: `agent_hub.operations.remote` imports
    `agent_hub.sessions.transitions`, which imports this package."""
    from agent_hub.operations import remote  # noqa: PLC0415 - remote imports sessions.transitions, which imports this

    return remote.busy(connection, task_id) is not None


def remote_child_busy(connection: Connection, task_id: UUID | str) -> bool:
    """A child of the task on another device than the task's main session is listed in a state other than `idle`,
    `suspended` or final, or step 4 reports it busy (`remote_child_reported_busy`: an instruction neither accepted nor
    refused, a running job): the main device cannot see its turn, jobs or operations, so it keeps the task from a
    release and from a cut (ADR-631 sections 2 and 5). So does a child there that worked and has not ended, whatever
    its state: it ends with the main session, and with it the files git does not hold - the main device answers
    `busy` for such a child of its own (`subagent_files`, 05-runner.md section 6.7) and does not know this one."""
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.session c WHERE c.task_id = %s AND c.depth > 0"
        " AND c.state NOT IN ('stopped', 'failed') AND (c.state NOT IN ('idle', 'suspended')"
        " OR EXISTS (SELECT 1 FROM hub.session_transition w WHERE w.session_id = c.id AND w.state = 'working'))"
        " AND c.device_id IS DISTINCT FROM"
        " (SELECT m.device_id FROM hub.session m WHERE m.task_id = c.task_id AND m.depth = 0"
        " ORDER BY m.created_at DESC, m.id DESC LIMIT 1))",
        (task_id,),
    ).fetchone()
    return bool(cast(tuple[bool], row)[0]) or remote_child_reported_busy(connection, task_id)


def busy(connection: Connection, task_id: UUID | str) -> str | None:
    """Why the task cannot move between turns now (section 2, as far as the hub knows it), None when it may:
    `subagent` (a subagent's turn runs), `remote_child` (`remote_child_busy`), `operation` (an operation is `accepted`
    or `executing`) or `marked` (a mark is open)."""
    row = cast(
        tuple[bool, bool, bool],
        connection.execute(
            "SELECT EXISTS (SELECT 1 FROM hub.session WHERE task_id = %s AND depth > 0 AND state = ANY(%s)),"
            " EXISTS (SELECT 1 FROM hub.operation WHERE task_id = %s AND state IN ('accepted', 'executing')),"
            f" EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = %s AND {OPEN_SQL})",
            (task_id, list(TURN_STATES), task_id, task_id),
        ).fetchone(),
    )
    found = (row[0], remote_child_busy(connection, task_id), row[1], row[2])
    for reason, hit in zip(("subagent", "remote_child", "operation", "marked"), found, strict=True):
        if hit:
            return reason
    return None


def cut_prompt(connection: Connection, task_id: UUID | str, session_id: UUID | str) -> str | None:
    """The queue prompt to deliver again when the hub's pre-filter lets the main session's running turn be cut, None
    when it does not (module docstring, section 6 step 2; the device's check guarantees the bound)."""
    turn = connection.execute(
        "SELECT received_at, reason FROM hub.session_transition WHERE session_id = %s AND state = 'working'"
        " ORDER BY seq DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    if turn is None or turn[1] in prompts.UNCOUNTED_TURNS:
        return None
    started = _turn_prompt(connection, task_id, session_id, turn[0])
    others = cast(
        tuple[bool],
        connection.execute(
            "SELECT EXISTS (SELECT 1 FROM hub.session WHERE task_id = %s AND id <> %s AND state = ANY(%s))",
            (task_id, session_id, list(TURN_STATES)),
        ).fetchone(),
    )[0]
    if started is None or others or remote_child_busy(connection, task_id):
        return None
    found = connection.execute(
        "SELECT id, type, session_id, state FROM hub.operation WHERE task_id = %s AND decided_at >= %s"
        " AND state <> ALL(%s) ORDER BY decided_at DESC, id DESC",
        (task_id, turn[0], list(REFUSED)),
    ).fetchall()
    waiting = next(
        (
            row[0]
            for row in found
            if row[1] in STARTS and str(row[2]) == str(session_id) and row[3] in ("received", "accepted", "executing")
        ),
        None,
    )
    if any(CLASSES.get(row[1]) != "read" for row in found if row[0] != waiting):
        return None
    return started


def _turn_prompt(connection: Connection, task_id: UUID | str, session_id: UUID | str, began: datetime) -> str | None:
    """The queue prompt the main session's counted step at `began` (the hub time of its newest `working` transition)
    delivered, None when that step delivered none: the newest prompt the routing counts as delivered, but only when the
    session's steps without that step deliver one prompt fewer (module docstring, "The hub's pre-filter of a cut")."""
    task, session = str(task_id), str(session_id)
    given = prompts.task_prompts(connection, [task])[task]
    mains = prompts.main_sessions(connection, [task])[task]
    delivered = {item.session_id: item for item in prompts.route(given, mains, task)}[session].delivered
    without = [_without_step(main, began) if main.session_id == session else main for main in mains]
    before = {item.session_id: item for item in prompts.route(given, without, task)}[session].delivered
    if not delivered or len(before) != len(delivered) - 1:
        return None
    return delivered[-1].event_id


def _without_step(main: prompts.Main, at: datetime) -> prompts.Main:
    """`main` without its counted step at `at`: one step fewer counted by number before `since`, or that step left out
    of the steps matched by time from `since` on (`prompts.main_sessions`)."""
    if main.since is not None and at >= main.since:
        steps = list(main.done_at or ())
        steps.remove(at)
        return replace(main, done_at=tuple(steps))
    return replace(main, done=main.done - 1)
