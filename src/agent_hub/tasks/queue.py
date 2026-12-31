"""The queue of a task's prompts and the withdrawal of a waiting prompt (03-api.md section 4.6, ADR-083 section 3;
KOR-46).

**Queue** (`GET /v1/tasks/{task}/queue`, `task:read`): the prompts routed to a live main session (neither `stopped`
nor `failed`) and not delivered yet, in event order (`agent_hub.sessions.prompts`: a prompt carried over is held by
the session it was carried to). Prompts of a failed session wait for "Retry" and are not in the queue; a withdrawn
prompt has left the routing. Each entry names its author, whether the hub received it from the author's agent
(`via_agent`), the holding session and its device and a state: `withdrawing` while a requested withdrawal is not
confirmed, else `waiting_for_device` when the session has no device or its device is not online
(`agent_hub.stream.presence`), else `waiting`. `withdrawals` lists the task's withdrawals, newest first (at most
`WITHDRAWALS_MAX`): `withdrawn` (confirmed), `withdrawing` (still pending in the routing) or `too_late` (no longer
pending and not withdrawn: it was delivered meanwhile).

**Undelivered.** An entry that is not being withdrawn and is still in the queue `UNDELIVERED_AFTER` after the hub
received it carries `undelivered {since, reason}`: the person sees on the task - in the web and with the tool
(`agent task queue`) - that the instruction has not reached the AI and why. The period is the watchdog's
`PROMPT_SECONDS` (5 minutes, `agent_hub.failover.watchdog`), after which the watchdog moves an idle or suspended
session's undelivered prompt to a next attempt - later by what the reports of the session's device run behind, and
later still where the device's heartbeat shows that the prompt was taken (`watchdog.report_lag`,
`watchdog.Judged.prompt_behind`, with their bounds in ADR-371); the mark comes at the end of the period all the same,
it tells the person about it and changes nothing. `since` is the
end of the period, `reason` - in this order - `device_offline` (the session's device is offline or there is none),
`session_held` (the session holds its prompts on purpose: a model-quota wait while the hub's order waits, its
`wait_until` or the wait of its current access order, a credit or budget stop - the watchdog's `HOLDS_SQL`; a session
still `suspended` with the reason `model_quota_exhausted` after its wait was lifted holds nothing and is
`session_paused`, unless its organization's credit is used up), `session_working` (another
turn of the session still runs), `session_paused` (the session is paused or being resumed), `session_starting` (the
session is still starting), `not_taken` (the session waits for input and its device has not delivered the prompt) or
`session_ending` (the session is stopping; the next one takes the prompt).

**Withdraw** (`POST /v1/tasks/{task}/prompts/{event}/withdraw`, `task:write`): only the prompt's author (a user's
agent acts as its user) may take back a prompt of the queue. One transaction, serialised with the follow-ups of the
task (the per-task prompt lock of `agent_hub.tasks.service`, then the task row):

- `404 not_found` when the event is not a prompt of the task, `403 forbidden` for another person's prompt;
- a repeat answers the current state of the withdrawal (`withdrawn`, or `withdrawing` while it is still pending);
  once it is neither, and for a prompt that is not in the queue (delivered, refused, held by a failed session), the
  answer is `409 version_conflict` (the hub has no `state_conflict` code);
- the holding session has **no device**: the prompt is withdrawn at once (`withdrawn_at`); a main session that never
  delivered a prompt and has nothing left to deliver is stopped as well (`stopped`, as a session without a device
  that its user stops);
- otherwise the device decides, because only it knows whether the guest has the prompt: a device that has not
  announced the feature `prompt.withdraw` is `409 peer_outdated` (`detail.devices`); else the request is stored, the
  device gets the hint `reconcile` and finds the prompt in `prompt_queue.withdrawn` of `GET /v1/device/state`; it
  reports `session.prompt_withdrawn` (`agent_hub.sessions.outbox`) or delivers the prompt (`too_late`). The first
  prompt waiting for a `working` main session is already at its guest (the runner hands it over at once, ADR-083
  section 3, amendment of 2026-12-02): its withdrawal ends `too_late`; the prompts behind it can be withdrawn.

The answer is `{state}`; the audit row `prompt.withdraw {state}` names the author and the prompt event, and the
`session` frame of the holding session tells the browsers to read the queue again.

The queue lists at most `QUEUE_MAX` prompts, the oldest; a longer one adds `truncated: true` (ADR-086 section 2). A
caller that names a `limit` (1 to `PAGE_MAX`, #2825) gets that many and never `truncated`. Either way `next_after` is
the `scope_seq` to pass as `after` for the next page (null at the end) and `total` the length of the whole queue, the
same on every page while nothing is delivered or sent.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents.store import acting_user
from agent_hub.audit.recorder import unchanged
from agent_hub.billing import credit
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import PROMPT_WITHDRAW, outdated_devices
from agent_hub.errors import HubError
from agent_hub.failover import watchdog
from agent_hub.http.context import HubContext
from agent_hub.orgs import rights
from agent_hub.sessions import prompts, rows
from agent_hub.sessions.derive import IDLE, RESUMING, STARTUP, STOPPED, SUSPENDED, WORKING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit, lock_task
from agent_hub.sessions.transitions import SessionRow, hub_transition, lock_session
from agent_hub.stream import presence
from agent_hub.tasks.service import PROMPT_LOCK, Outcome

Connection = psycopg.Connection[Any]
WITHDRAWALS_MAX = 100
QUEUE_MAX = 10_000
PAGE_MAX = 200
"""The largest `limit` of a page of the queue (`q_limit_list` of `contracts/common.json`)."""
UNDELIVERED_AFTER = timedelta(seconds=watchdog.PROMPT_SECONDS)
"""A prompt still in the queue this long after the hub received it is shown as not delivered, with its reason: the
period after which the watchdog takes an idle or suspended session's undelivered prompt to a next attempt at the
earliest (reused, so the person learns of a stuck instruction no later than the platform acts on it; module
docstring)."""
RECONCILE_HINT = "reconcile"
CONFLICT = "version_conflict"


def live_mains(connection: Connection, task_id: UUID | str) -> dict[str, UUID | None]:
    """The device (or None) of every live main session of the task (neither `stopped` nor `failed`), by ID."""
    found = connection.execute(
        "SELECT id, device_id FROM hub.session WHERE task_id = %s AND depth = 0 AND state NOT IN ('stopped', 'failed')",
        (task_id,),
    ).fetchall()
    return {str(row[0]): row[1] for row in found}


def queued(
    connection: Connection, task_id: UUID | str, routed: Mapping[str, prompts.Routed] | None = None
) -> tuple[dict[str, tuple[prompts.Prompt, prompts.Routed]], list[tuple[prompts.Prompt, str, UUID | None]]]:
    """Every pending prompt of the task with its holder (`agent_hub.sessions.prompts.holders`) and the queue: the
    prompts held by a live main session with that session and its device, in event order. `routed` is the task's
    routing when the caller read it already in the same transaction (`withdraw`), so it is not read twice."""
    held = prompts.holders(prompts.routing(connection, [task_id]) if routed is None else routed)
    live = live_mains(connection, task_id)
    queue = [
        (prompt, item.session_id, live[item.session_id]) for prompt, item in held.values() if item.session_id in live
    ]
    return held, sorted(queue, key=lambda entry: entry[0].scope_seq)


def session_states(connection: Connection, session_ids: list[str], now: datetime) -> dict[str, tuple[str, bool]]:
    """`(state, holds)` of each of the sessions, by ID; `holds`: it holds its prompts on purpose - the rule of
    `agent_hub.failover.watchdog`: a model-quota wait while the hub's order waits, a credit or budget stop, or a session
    suspended for model quota while its organization's credit is used up (credit first, read only for such sessions)."""
    found = connection.execute(
        f"SELECT s.id, s.state, {watchdog.HOLDS_SQL}, {watchdog.QUOTA_PAUSED}, s.org_id FROM hub.session s"
        " WHERE s.id = ANY(%s::uuid[])",
        (list(watchdog.HOLDING_REASONS), sorted(set(session_ids))),
    ).fetchall()
    paused = {row[4] for row in found if not row[2] and row[3]}
    exhausted = credit.exhausted_orgs(connection, sorted(paused, key=str), now) if paused else {}
    return {
        str(row[0]): (str(row[1]), bool(row[2]) or (bool(row[3]) and exhausted.get(str(row[4]), False)))
        for row in found
    }


REASON_OF_STATE = {
    WORKING: "session_working",
    SUSPENDED: "session_paused",
    RESUMING: "session_paused",
    IDLE: "not_taken",
    **dict.fromkeys(STARTUP, "session_starting"),
}
"""The reason of an undelivered prompt by the state of its session; any other state (`stopping`) is `session_ending`."""


def undelivered_reason(state: str, session: tuple[str, bool] | None) -> str:
    """Why a prompt past `UNDELIVERED_AFTER` has still not reached its session (module docstring, "Undelivered")."""
    session_state, holds = session or ("", False)
    if state == "waiting_for_device":
        return "device_offline"
    if holds:
        return "session_held"
    return REASON_OF_STATE.get(session_state, "session_ending")


def queue_json(
    connection: Connection, task_id: UUID, now: datetime, window: int, *, after: int = 0, limit: int | None = None
) -> dict[str, Any]:
    """The answer of `GET /v1/tasks/{task}/queue` (module docstring): the prompts behind the `scope_seq` `after`, at
    most `limit` (default `QUEUE_MAX`). Everything read per prompt is read for the page alone."""
    held, queue = queued(connection, task_id)
    size = QUEUE_MAX if limit is None else limit
    rest = [entry for entry in queue if entry[0].scope_seq > after]
    shown = rest[:size]
    agent = prompts.via_agent(connection, [prompt.event_id for prompt, _session, _device in shown])
    withdrawing = prompts.withdrawing_of_task(connection, task_id)
    devices = {device for _prompt, _session, device in shown if device is not None}
    online = presence.online_devices(connection, list(devices), now, window)
    overdue = now - UNDELIVERED_AFTER
    late = {session for prompt, session, _device in shown if prompt.received_at <= overdue}
    states = session_states(connection, list(late), now) if late else {}
    # what every prompt of a session shares is worked out once per session, not per prompt (up to `QUEUE_MAX`)
    holding: dict[str, tuple[str | None, str, str]] = {}
    for session, device in {session: device for _prompt, session, device in shown}.items():
        state = "waiting" if device in online else "waiting_for_device"
        reason = undelivered_reason(state, states.get(session))
        holding[session] = (None if device is None else str(device), state, reason)
    entries = []
    for prompt, session, _device in shown:
        device_text, state, reason = holding[session]
        event, received = prompt.event_id, prompt.received_at
        taken_back = event in withdrawing
        entry: dict[str, Any] = {
            "event_id": event,
            "author_id": prompt.author_id,
            "via_agent": event in agent,
            "scope_seq": prompt.scope_seq,
            "received_at": format_time(received),
            "session_id": session,
            "device_id": device_text,
            "state": "withdrawing" if taken_back else state,
        }
        if not taken_back and received <= overdue:
            entry["undelivered"] = {"since": format_time(received + UNDELIVERED_AFTER), "reason": reason}
        entries.append(entry)
    withdrawals = connection.execute(
        "SELECT event_id, requested_at, withdrawn_at FROM hub.prompt_withdrawal WHERE task_id = %s"
        " ORDER BY requested_at DESC, event_id DESC LIMIT %s",
        (task_id, WITHDRAWALS_MAX),
    ).fetchall()
    return {
        "task_id": str(task_id),
        "prompts": entries,
        "next_after": shown[-1][0].scope_seq if len(rest) > size else None,
        "total": len(queue),
        "withdrawals": [
            {
                "event_id": str(event),
                "state": "withdrawn" if withdrawn is not None else "withdrawing" if str(event) in held else "too_late",
                "requested_at": format_time(requested),
            }
            for event, requested, withdrawn in withdrawals
        ],
        **({"truncated": True} if limit is None and len(rest) > size else {}),
    }


def read_queue(
    context: HubContext, user: UUID, task_id: UUID, *, after: int = 0, limit: int | None = None
) -> dict[str, Any]:
    """`GET /v1/tasks/{task}/queue`: `404 not_found` for an unknown task or one the user may not read."""
    with context.pool.connection() as connection:
        found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_READ, wg_id=found[0])
        window = context.config.device_online_seconds
        return queue_json(connection, task_id, context.clock(), window, after=after, limit=limit)


def _repeat(connection: Connection, task_id: UUID, event_id: str, withdrawn_at: datetime | None) -> str:
    """The current state of a withdrawal requested before (module docstring)."""
    if withdrawn_at is None and event_id not in queued(connection, task_id)[0]:
        raise HubError(CONFLICT)
    unchanged()
    return "withdrawing" if withdrawn_at is None else "withdrawn"


def _stop_if_empty(
    connection: Connection, task: TaskRow, session_id: str, now: datetime, *, actor: Actor, effects: Effects
) -> None:
    """Stop a main session without a device that never delivered a prompt and has nothing left to deliver."""
    routed = prompts.routing(connection, [task.id])[session_id]
    if routed.delivered or routed.pending:
        return
    session = cast(SessionRow, lock_session(connection, session_id))
    hub_transition(connection, task, session, STOPPED, now, actor=actor, effects=effects)


def withdraw(context: HubContext, user: UUID, task_id: UUID, event_id: UUID) -> Outcome:
    """`POST /v1/tasks/{task}/prompts/{event}/withdraw` (module docstring)."""
    now = context.clock()
    actor = Actor("user", user)
    with context.pool.connection() as connection, connection.transaction():
        found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_WRITE, wg_id=found[0], write=True)
        connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, str(task_id)))
        task = cast(TaskRow, lock_task(connection, task_id))
        author = connection.execute(
            "SELECT author_id FROM hub.event WHERE id = %s AND task_id = %s AND scope_id = %s AND kind = 'prompt'",
            (event_id, task_id, found[0]),
        ).fetchone()
        if author is None:
            raise HubError("not_found")
        if acting_user(connection, author[0]) != user:
            raise HubError("forbidden")
        event = str(event_id)
        before = connection.execute(
            "SELECT withdrawn_at FROM hub.prompt_withdrawal WHERE event_id = %s", (event_id,)
        ).fetchone()
        if before is not None:
            return Outcome(body={"state": _repeat(connection, task_id, event, before[0])})
        routed = prompts.routing(connection, [task_id])
        _held, queue = queued(connection, task_id, routed)
        holder = next(((session, device) for prompt, session, device in queue if prompt.event_id == event), None)
        if holder is None or prompts.was_delivered(routed, event):
            # a prompt delivered again after a device failure (ADR-087) was delivered once: it stays
            raise HubError(CONFLICT)
        session_id, device = holder
        if device is not None and outdated_devices(connection, [str(device)], PROMPT_WITHDRAW):
            raise HubError("peer_outdated", detail={"devices": [str(device)]})
        state = "withdrawn" if device is None else "withdrawing"
        connection.execute(
            "INSERT INTO hub.prompt_withdrawal (event_id, task_id, requested_by, requested_at, withdrawn_at)"
            " VALUES (%s, %s, %s, %s, %s)",
            (event_id, task_id, user, now, now if device is None else None),
        )
        outcome = Outcome(body={"state": state})
        if device is None:
            _stop_if_empty(connection, task, session_id, now, actor=actor, effects=outcome.effects)
        else:
            outcome.effects.hint(device, RECONCILE_HINT, {})
        audit(
            connection,
            actor,
            "prompt.withdraw",
            task,
            now,
            detail={"state": state},
            session_id=UUID(session_id),
            device_id=device,
            target=("event", event_id),
        )
        outcome.effects.org_frame(task.org_id, "session", rows.session_frame(connection, session_id))
    return outcome
