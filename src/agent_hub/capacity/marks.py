"""The release mark of a main session and the end of a released session (ADR-631 sections 2, 3, 5 and 6).

**The mark `release_requested`** (`request`): the hub time of the request, the target with room the hub chose, `cut`
and - with a cut - the queue prompt to deliver again (`prompt_event_id`), on the session row; not a state, the session
keeps its state. The task records the time of its newest request (`move_requested_at`, the cooldown of the job). The
mark is **open** until `close`: the device's `busy`, no answer within `RELEASE_TIMEOUT` plus `DELIVERY_WINDOW`
(`expire`), or the end of the session (`ended`). While it is open and the device has not answered, the device state
lists `release: {reason, within_s, cut, prompt_event_id?}` with the session (`listing`).

**Held back** (`holding`, `moving`): while the mark is open on a session that has not begun to end, and while the
session is `stopping` with reason `device_short`, the hub routes new prompts to it as today but lists none of them to
the device and creates no session for them (`agent_hub.tasks.service.add_prompt`); the end creates the next session
with all of them. New operations of the task's sessions are refused with `503 unavailable`, `detail.reason`
`device_short` and `Retry-After` (`refuse_operation`, called by `agent_hub.operations.register` under `AUDIT_LOCK` and
the task lock): the runner registers them again later.

**The answer** (`settle`, outbox item `session_release`): the first answer of a request is recorded (`release_outcome`),
also when the mark was already cleared (a late `cutting` keeps its prompt for the end). `busy` clears an open mark: the
held-back prompts are listed to the device again (hint `reconcile`), the task's operations are accepted again and the
task stays; a `busy` to a cut sets `move_after_turn`, so the task moves right after its turn. `releasing` and `cutting`
keep the mark until the end.

**The end** (`ended`): every end of a main session that carries an open mark, that was `stopping` with
`device_short`, that ended with `device_short` or whose device answered `releasing`/`cutting` clears the mark and
creates at most one next main session (`moved_from`, unique) - none for a closed task, after a person's stop
(`session.control` `stop`), when the session is not the task's newest main session any more, when the caller made one
already, or when no undelivered prompt waits. After `cutting` the cut turn is repeated: the session's
`redeliver_event_id` is the request's `prompt_event_id`, which the routing hands to the next session first
(`agent_hub.sessions.prompts`). The next session goes to the stored target while it still has room, else to the next
candidate with room (`agent_hub.capacity.room`), else to the scheduler; it is created after the session's end and after
every prompt it takes, so `resume_from` names the released session and its restore waits for the final checkpoint. A
move to another device writes the audit row `task.moved {from_device, to_device, reason, cut}`.

**What keeps a task on its device** (section 2 and 5, as far as the hub knows it): `bound_to_device` (pinned, a
dedicated Mac, the main orchestrator's session) and `busy` (a subagent's turn runs, an operation is `accepted` or
`executing`, a mark is open). The device checks the rest when it decides (05-runner.md, ADR-631 section 3 step 2).

**The bound of a cut** (`cut_prompt`, section 6 step 2): the turn began with the newest `working` transition of the
main session (device time); it must have been started by a queue prompt (not `platform_prompt` or `typed_prompt`) that
the routing counts as delivered; no other session of the task has a turn running; and no operation of any session of
the task was requested since then (its device time) whose class (`contracts/ops/classes.json`,
`agent_hub.profiles.model.CLASSES`) is not `read`, in any state but `rejected` and `denied` - except the newest
`workvm.request` or `browser.open` of the main session that has not ended (the start that waits).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import hosted
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import room
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.outbox.base import ItemContext, moment, session_on_device
from agent_hub.outbox.bodies import SessionReleaseBody
from agent_hub.profiles.model import CLASSES
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Decision, Placement
from agent_hub.sessions import prompts, rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import create_main_session
from agent_hub.sessions.taskstate import HUB, TaskRow, audit, lock_task, refresh_task
from agent_hub.usage import binding

Connection = psycopg.Connection[Any]
REASON = prompts.MOVE_REASON
"""The reason of a move (`contracts/common.json#/$defs/move_reason`) and of the end of a released session."""
RELEASE_TIMEOUT = 60
"""`within_s` of a release request: the seconds after the device read it within which it may answer (section 3)."""
DELIVERY_WINDOW = 60
"""What the hub waits beyond `RELEASE_TIMEOUT` before it clears an unanswered mark: the outbox's delivery and the
device's reconcile of 30 s when the hint was lost (section 3 step 5)."""
MOVE_COOLDOWN = timedelta(minutes=30)
"""The job does not move a task again within this time of its newest release request (section 2)."""
RETRY_AFTER_SECONDS = 15
"""The `Retry-After` of a refused operation while its task moves (one round of the job)."""
RECONCILE_HINT = "reconcile"
MOVED = "task.moved"
TURN_STATES = ("working", "resuming")
"""States of a session whose turn runs."""
STARTS = ("workvm.request", "browser.open")
"""The operations whose start may wait in the device's VM queue (section 6)."""
REFUSED = ("rejected", "denied")
"""Operation states refused before any effect (section 6 step 2)."""
OPEN_SQL = "(s.release_requested_at IS NOT NULL AND s.release_closed_at IS NULL)"
"""SQL over `hub.session s`: the mark is open."""
STOPPING_SHORT_SQL = f"(s.state = 'stopping' AND s.state_reason = '{REASON}')"
"""SQL over `hub.session s`: the device ends the session for a move."""
HELD_SQL = f"(({OPEN_SQL} AND s.state NOT IN ('stopping', 'stopped', 'failed')) OR {STOPPING_SHORT_SQL})"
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
    prompt_event_id: str | None = None,
) -> None:
    """Set the mark with the target on the locked main session of the task on the device (module docstring; a cut
    with `prompt_event_id`) and tell the device."""
    connection.execute(
        "UPDATE hub.session SET release_requested_at = %s, release_closed_at = NULL, release_target = %s,"
        " release_cut = %s, release_event_id = %s, release_outcome = NULL WHERE id = %s",
        (now, target, prompt_event_id is not None, prompt_event_id, session_id),
    )
    connection.execute(
        "UPDATE hub.task SET move_requested_at = %s, move_after_turn = NULL WHERE id = %s", (now, task_id)
    )
    effects.hint(device_id, RECONCILE_HINT, {})


def close(connection: Connection, session_id: UUID | str, now: datetime) -> bool:
    """Clear an open mark; whether one was open."""
    found = connection.execute(
        "UPDATE hub.session s SET release_closed_at = %s WHERE s.id = %s AND " + OPEN_SQL + " RETURNING s.id",
        (now, session_id),
    ).fetchone()
    return found is not None


def listing(connection: Connection, session_ids: list[str]) -> dict[str, dict[str, Any]]:
    """The release request of each session among `session_ids` with an open, unanswered mark (`release` of the device
    state)."""
    found: dict[str, dict[str, Any]] = {}
    for session_id, cut, prompt in connection.execute(
        "SELECT s.id, s.release_cut, s.release_event_id FROM hub.session s WHERE s.id = ANY(%s::uuid[])"
        f" AND {OPEN_SQL} AND s.release_outcome IS NULL AND s.state NOT IN ('stopping', 'stopped', 'failed')",
        (session_ids,),
    ).fetchall():
        item: dict[str, Any] = {"reason": REASON, "within_s": RELEASE_TIMEOUT, "cut": bool(cut)}
        if prompt is not None:
            item["prompt_event_id"] = str(prompt)
        found[str(session_id)] = item
    return found


def held(connection: Connection, session_ids: list[str]) -> set[str]:
    """The sessions among `session_ids` whose prompts the hub holds back (module docstring)."""
    return {
        str(row[0])
        for row in connection.execute(
            f"SELECT s.id FROM hub.session s WHERE s.id = ANY(%s::uuid[]) AND {HELD_SQL}", (session_ids,)
        ).fetchall()
    }


def moving(connection: Connection, task_id: UUID | str) -> bool:
    """A session of the task is held (module docstring): the task is moving."""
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
    """The device's answer `session_release` (module docstring): the session must run on the pushing device."""
    moment(body.at)
    _org, _wg, task_id, session_id = session_on_device(item, body.session_id)
    task = cast(TaskRow, lock_task(item.connection, task_id))
    item.connection.execute("SELECT id FROM hub.session WHERE id = %s FOR UPDATE", (session_id,))
    found = mark_of(item.connection, session_id)
    if found.requested_at is None or found.outcome is not None:
        return  # no request, or the request was answered already: an answer is sent once per request
    item.connection.execute("UPDATE hub.session SET release_outcome = %s WHERE id = %s", (body.outcome, session_id))
    if body.outcome != "busy" or not close(item.connection, session_id, item.now):
        return
    if found.cut:
        item.connection.execute("UPDATE hub.task SET move_after_turn = %s WHERE id = %s", (item.now, task.id))
    item.effects.hint(item.device, RECONCILE_HINT, {})
    refresh_task(item.connection, task, item.now, HUB, item.effects)


def expire(connection: Connection, session_id: UUID, now: datetime, effects: Effects) -> bool:
    """Clear an unanswered mark after `RELEASE_TIMEOUT` plus `DELIVERY_WINDOW` (section 3 step 5): its held-back
    prompts are listed to the device again and the task stays. Lock order of `failover.sweep` with `SKIP LOCKED`;
    whether it cleared the mark."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    found = connection.execute(
        "SELECT t.id, s.device_id FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s",
        (session_id,),
    ).fetchone()
    if found is None:
        return False
    task = connection.execute(
        "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s FOR UPDATE SKIP LOCKED",
        (found[0],),
    ).fetchone()
    locked = connection.execute(
        f"SELECT s.id FROM hub.session s WHERE s.id = %s AND {OPEN_SQL} AND s.release_outcome IS NULL"
        f" AND NOT {STOPPING_SHORT_SQL} AND s.release_requested_at <= %s FOR UPDATE OF s SKIP LOCKED",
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
    """Why the task stays on its device whatever happens (section 5), None when it may move: `pinned` (ADR-075 section
    6), `mac` (a dedicated Mac: a succeeded `mac.request` without a later succeeded `mac.release`, ADR-325) or
    `orchestrator` (the hosted orchestrator's task, or a session with a main orchestrator that is not revoked)."""
    if load.task_pin(connection, task_id) is not None:
        return "pinned"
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


def busy(connection: Connection, task_id: UUID | str) -> str | None:
    """Why the task cannot move between turns now (section 2, as far as the hub knows it), None when it may:
    `subagent` (a subagent's turn runs), `operation` (an operation is `accepted` or `executing`) or `marked` (a mark is
    open)."""
    row = cast(
        tuple[bool, bool, bool],
        connection.execute(
            "SELECT EXISTS (SELECT 1 FROM hub.session WHERE task_id = %s AND depth > 0 AND state = ANY(%s)),"
            " EXISTS (SELECT 1 FROM hub.operation WHERE task_id = %s AND state IN ('accepted', 'executing')),"
            f" EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = %s AND {OPEN_SQL})",
            (task_id, list(TURN_STATES), task_id, task_id),
        ).fetchone(),
    )
    for reason, found in zip(("subagent", "operation", "marked"), row, strict=True):
        if found:
            return reason
    return None


def cut_prompt(connection: Connection, task_id: UUID | str, session_id: UUID | str) -> str | None:
    """The queue prompt to deliver again when the main session's running turn may be cut, None when the bound does not
    hold (module docstring, section 6 step 2)."""
    turn = connection.execute(
        "SELECT at, reason FROM hub.session_transition WHERE session_id = %s AND state = 'working'"
        " ORDER BY seq DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    if turn is None or turn[1] in prompts.UNCOUNTED_TURNS:
        return None
    delivered = prompts.routing(connection, [task_id])[str(session_id)].delivered
    others = cast(
        tuple[bool],
        connection.execute(
            "SELECT EXISTS (SELECT 1 FROM hub.session WHERE task_id = %s AND id <> %s AND state = ANY(%s))",
            (task_id, session_id, list(TURN_STATES)),
        ).fetchone(),
    )[0]
    if not delivered or others:
        return None
    found = connection.execute(
        "SELECT id, type, session_id, state FROM hub.operation WHERE task_id = %s AND created_at >= %s"
        " AND state <> ALL(%s) ORDER BY created_at DESC, id DESC",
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
    return delivered[-1].event_id


def _person_stopped(connection: Connection, session_id: UUID | str) -> bool:
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.audit WHERE session_id = %s AND action = 'session.control'"
        " AND detail->>'action' = 'stop')",
        (session_id,),
    ).fetchone()
    return bool(cast(tuple[bool], row)[0])


def _newest_main(connection: Connection, task_id: UUID) -> str:
    row = connection.execute(
        "SELECT id FROM hub.session WHERE task_id = %s AND depth = 0 ORDER BY created_at DESC, id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return str(cast(tuple[UUID], row)[0])


def placement(
    connection: Connection, task: TaskRow, source: str, now: datetime, *, prefer: str | None = None
) -> Decision:
    """Where the next main session of a moved task goes: the stored target `prefer` while it still has room, else the
    next candidate with room, else the scheduler's decision (module docstring)."""
    online = binding.online_window()
    found = room.pick(
        connection, room.plan(connection, task, room.device(connection, source, now), now, online), now, prefer=prefer
    )
    if found is not None:
        return found
    return load.decide(connection, task.wg_id, now, online, pin=load.task_pin(connection, task.id), owner=task.owner_id)


def moved(
    connection: Connection,
    task: TaskRow,
    decision: Decision,
    now: datetime,
    *,
    session_id: UUID,
    source: str,
    cut: bool,
) -> None:
    """The audit row `task.moved` of the next main session `session_id` placed on another device than `source`
    (section 9)."""
    if not isinstance(decision, Placement) or decision.device_id == source:
        return
    audit(
        connection,
        HUB,
        MOVED,
        task,
        now,
        detail={"from_device": source, "to_device": decision.device_id, "reason": REASON, "cut": cut},
        session_id=session_id,
        device_id=UUID(decision.device_id),
    )


def ended(
    connection: Connection, task: TaskRow, session_id: UUID, now: datetime, effects: Effects, *, create: bool = True
) -> UUID | None:
    """After a main session of the locked task ended (the caller holds the task and the session): clear its mark and
    create the next main session (module docstring, "The end"); its ID, None when none is due. `create` False: the
    caller created a successor already."""
    row = cast(
        tuple[Any, ...],
        connection.execute(
            "SELECT s.depth, s.device_id, s.state_reason, EXISTS (SELECT 1 FROM hub.session_transition t"
            f" WHERE t.session_id = s.id AND t.state = 'stopping' AND t.reason = '{REASON}')"
            " FROM hub.session s WHERE s.id = %s",
            (session_id,),
        ).fetchone(),
    )
    mark = mark_of(connection, session_id)
    released = row[2] == REASON or bool(row[3]) or mark.outcome in ("releasing", "cutting")
    if row[0] != 0 or not (mark.open or released):
        return None
    close(connection, session_id, now)
    if (
        not create
        or task.state == "closed"
        or _person_stopped(connection, session_id)
        or _newest_main(connection, task.id) != str(session_id)
    ):
        return None
    again: tuple[prompts.Prompt, ...] = ()
    routed = prompts.routing(connection, [task.id])[str(session_id)]
    if mark.outcome == "cutting" and mark.prompt_event_id is not None:
        again = tuple(prompt for prompt in routed.delivered if prompt.event_id == mark.prompt_event_id)
        if again:
            connection.execute(
                "UPDATE hub.session SET redeliver_event_id = %s WHERE id = %s", (mark.prompt_event_id, session_id)
            )
    takes = (*again, *routed.pending)
    if not takes:
        return None
    source = str(row[1])
    decision = placement(connection, task, source, now, prefer=mark.target if mark.open else None)
    created = max(now, takes[-1].received_at + prompts.TICK)
    next_id = UUID(uuid7(int(created.timestamp() * 1000)))
    create_main_session(
        connection,
        task,
        next_id,
        decision,
        created,
        actor=HUB,
        effects=effects,
        reason=REASON,
        triggered_by=prompts.first_author(connection, takes),
    )
    connection.execute("UPDATE hub.session SET moved_from = %s WHERE id = %s", (session_id, next_id))
    effects.org_frame(task.org_id, "session", rows.session_frame(connection, next_id))
    moved(connection, task, decision, created, session_id=next_id, source=source, cut=bool(again))
    return next_id
