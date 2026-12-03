"""Local sessions on their starter's own computer (KONZEPT E-47, ADR-308 second revision; 03-api.md sections 4.6.1,
4.6.5).

A local session runs on no device: its starter's computer is not enrolled. The starter's paired agent (the agent tool's
`local bridge`, ADR-082) reports it and writes its text log; the hub binds both to the person who started it
(`hub.session.triggered_by`).

- `LOCAL`: the decision `POST /v1/tasks` passes for a local main session (`create_main_session(local=True)` places
  nothing: no device, no scheduler, no `session.start` hint).
- `live_local(connection, task_id)`: the task's newest main session when it is local and has not ended (a prompt to it
  is refused, `409 session_local`).
- `report(context, user, session_id, state, reason)` (`POST /v1/sessions/{session}/local`, `task:write`): only for a
  local session and only by its starter or the starter's own-identity agent (`403 forbidden`; an agent is never more
  and never less than its user, 11-agent-access.md section 6). The current state again is the heartbeat; `working`,
  `stopped` and `failed` are the transitions of the session state machine (`derive.step`; a refused one is
  `400 request_invalid`), stored with the person as actor (`transitions.record`). Every call sets `local_seen_at`; the
  answer names the session's state and the pending control (`interrupt`, `stop` or null), which it clears. A session
  the hub already ended with a kept `stop` (its task was closed, `agent_hub.tasks.service.stop_sessions`) answers its
  final state and `stop` instead of refusing, until the agent reports the end (`stopped` or `failed`, which leaves the
  session's own final state and reason as they are), so it ends Claude Code on the person's computer.
- `keep_control(connection, session_id, action)`: `POST /v1/sessions/{session}/control` of a live local session and
  the close of its task keep the action for the next heartbeat; False for every other session.
- `unreachable_pass(context)` (job `localsessions.unreachable`): a live local session without a call for
  `UNREACHABLE_SECONDS` (the computer slept, lost its network or was switched off; the bridge ended) fails with
  `local_unreachable`.
- `add_input(context, user, session_id, event)` (`POST /v1/sessions/{session}/input`, `task:write`): stores the
  `session.input` event (the session's workgroup, task and session in the header) when the session is local and not
  ended (`409 session_ended`) and the author is its `triggered_by` or that person's own-identity agent
  (`403 input_forbidden`); the bridge reads it with the events of the task. A replay answers the stored `scope_seq`.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents.store import acting_user
from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.events.store import append_events
from agent_hub.http.context import HubContext
from agent_hub.orgs import rights
from agent_hub.scheduler.core import NoPlacement
from agent_hub.sessions.derive import ALLOWED, FAILED, FINAL, STOPPED, WORKING, step
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, lock_task
from agent_hub.sessions.transitions import SessionRow, TransitionRefused, check_reason, lock_session, record

Connection = psycopg.Connection[Any]
INPUT_KIND = "session.input"
LOCAL = NoPlacement("local_session")
"""The decision of a local main session: `create_main_session(local=True)` does not apply it."""
REPORTED = frozenset({WORKING, STOPPED, FAILED})
"""The states the starter's agent reports."""
CONTROLS = frozenset({"interrupt", "stop"})
UNREACHABLE_SECONDS = 600
UNREACHABLE_REASON = "local_unreachable"


def live_local(connection: Connection, task_id: UUID) -> bool:
    row = connection.execute(
        "SELECT local_session, state FROM hub.session WHERE task_id = %s AND depth = 0"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return row is not None and bool(row[0]) and row[1] not in FINAL


def keep_control(connection: Connection, session_id: UUID, action: str) -> bool:
    """Keep `action` for the next heartbeat of a live local session; False when the session is not local or ended."""
    kept = connection.execute(
        "UPDATE hub.session SET local_control = %s WHERE id = %s AND local_session"
        " AND state NOT IN ('stopped', 'failed') RETURNING id",
        (action, session_id),
    ).fetchone()
    return kept is not None


def _starter_session(connection: Connection, user: UUID, session_id: UUID, author: str) -> tuple[UUID, UUID]:
    """`(task_id, wg_id)` of a local session the caller started (`not_found`, `forbidden` otherwise)."""
    found = connection.execute(
        "SELECT task_id, wg_id, local_session, triggered_by FROM hub.session WHERE id = %s", (session_id,)
    ).fetchone()
    if found is None:
        raise HubError("not_found")
    rights.require(connection, user, rights.TASK_WRITE, wg_id=found[1], write=True)
    if not found[2] or found[3] != user or acting_user(connection, UUID(author)) != user:
        raise HubError("forbidden")
    return cast(UUID, found[0]), cast(UUID, found[1])


def report(
    context: HubContext,
    user: UUID,
    session_id: UUID,
    state: str,
    reason: str | None,
    *,
    author: str,
    effects: Effects,
) -> dict[str, Any]:
    """`POST /v1/sessions/{session}/local` (module docstring); the effects are sent after the commit by the caller."""
    if state not in REPORTED:
        raise HubError("request_invalid", detail={"pointers": ["/state"]})
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        task_id, _wg = _starter_session(connection, user, session_id, author)
        task = cast(TaskRow, lock_task(connection, task_id))
        session = cast(SessionRow, lock_session(connection, session_id))
        kept = connection.execute("SELECT local_control FROM hub.session WHERE id = %s", (session_id,)).fetchone()
        stop_kept = kept is not None and kept[0] == "stop"
        # the end of an ended session is its heartbeat (follow-up to #399): its final state again, or - with a kept
        # stop - the agent's end after that stop (`stopped` from a followed session whose tmux session it ended, also
        # when the hub failed it meanwhile); no transition, and no reason is checked: the agent knows the state from
        # the hub's answer, not its reason
        ended = session.state in FINAL and state in FINAL and (state == session.state or stop_kept)
        checked = None if ended else check_reason(state, reason)
        if session.state in FINAL and state not in FINAL and stop_kept:
            # the hub ended it while Claude Code still runs (the task was closed, or a kept stop outlived the silence
            # of `local_unreachable`): the stop goes to the agent with every such call until the agent reports the
            # end, so a lost answer loses no stop (its report of an end is the heartbeat below, clearing it)
            connection.execute("UPDATE hub.session SET local_seen_at = %s WHERE id = %s", (now, session_id))
            unchanged()
            return {"state": session.state, "control": "stop"}
        if ended:
            state = session.state  # the session's own final state stays and is answered
        if session.state != state:
            if step(session.state, state) != ALLOWED:
                raise TransitionRefused(session.state, state)
            record(
                connection,
                task,
                session,
                state,
                checked,
                at=now,
                received_at=now,
                actor=Actor("user", user),
                effects=effects,
            )
        else:
            unchanged()  # the heartbeat: no transition, no audit row
        connection.execute(
            "UPDATE hub.session SET local_seen_at = %s, local_control = NULL WHERE id = %s", (now, session_id)
        )
        control = None if kept is None or state in FINAL else kept[0]
    return {"state": state, "control": control if control in CONTROLS else None}


def unreachable_pass(context: Any) -> int:
    """Fail every live local session without a call of its starter's agent for `UNREACHABLE_SECONDS`; their number."""
    now: datetime = context.clock()
    limit = now - timedelta(seconds=UNREACHABLE_SECONDS)
    with context.pool.connection() as connection:
        due = [
            (cast(UUID, row[0]), cast(UUID, row[1]))
            for row in connection.execute(
                "SELECT id, task_id FROM hub.session WHERE local_session AND state NOT IN ('stopped', 'failed')"
                " AND COALESCE(local_seen_at, created_at) < %s ORDER BY created_at, id",
                (limit,),
            ).fetchall()
        ]
    ended = 0
    for session_id, task_id in due:
        effects = Effects()
        with context.pool.connection() as connection, connection.transaction():
            task = lock_task(connection, task_id)
            session = lock_session(connection, session_id)
            seen = connection.execute(
                "SELECT COALESCE(local_seen_at, created_at) < %s FROM hub.session WHERE id = %s", (limit, session_id)
            ).fetchone()
            if task is None or session is None or session.state in FINAL or not (seen and seen[0]):
                continue  # a call came in meanwhile, or it ended
            if step(session.state, FAILED) != ALLOWED:
                continue
            record(
                connection,
                task,
                session,
                FAILED,
                UNREACHABLE_REASON,
                at=now,
                received_at=now,
                actor=Actor("hub"),
                effects=effects,
            )
            ended += 1
        effects.flush()
    return ended


def _check_header(event: object, session: tuple[Any, ...]) -> None:
    header = event.get("header") if isinstance(event, dict) else None
    if not isinstance(header, dict):
        raise HubError("request_invalid", detail={"pointers": ["/event/header"]})
    task_id, wg_id, session_id = session[1], session[2], session[0]
    expected = {"kind": INPUT_KIND, "scope": "wg", "scope_id": str(wg_id), "task": str(task_id)}
    expected["session"] = str(session_id)
    for name, value in expected.items():
        if header.get(name) != value:
            raise HubError("request_invalid", detail={"pointers": [f"/event/header/{name}"]})


def add_input(context: HubContext, user: UUID, session_id: UUID, event: dict[str, Any], *, author: str) -> Any:
    """`POST /v1/sessions/{session}/input` (module docstring); returns the stored events for the announcement."""
    with context.pool.connection() as connection, connection.transaction():
        found = connection.execute(
            "SELECT id, task_id, wg_id, state, local_session, triggered_by FROM hub.session WHERE id = %s",
            (session_id,),
        ).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_WRITE, wg_id=found[2], write=True)
        _check_header(event, found)
        if not found[4]:
            raise HubError("input_forbidden")
        if found[3] in FINAL:
            raise HubError("session_ended")
        if found[5] != user or acting_user(connection, UUID(author)) != user:
            raise HubError("input_forbidden")
        stored = append_events(
            connection, [event], author, now=context.clock(), root_key=context.config.platform_root_key
        )
        if stored[0].replayed:
            unchanged()
        return cast(list[Any], stored)
