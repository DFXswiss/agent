"""Stop of a session (05-runner.md sections 6.3 and 3.5, 03-api.md sections 6.1 and 7.1).

`stop_session(env, session_id, reason=None)`: `stopping` (with the reason, e.g. `unassigned`), then the guest control
action `stop` (`systemctl stop agent-session-<id>`: SIGTERM, 10 s, SIGKILL; tmux window closed), then `stopped`.
The guest journals `stopping`/`stopped` as well; `records.advance` makes each one transition only.

- A session whose VM is not running (stopped, deleted) or whose guest does not know it (`not_found`) cannot run any
  more: it becomes `stopped` at once.
- A child session that ended so while its VM still exists was never stopped in its guest, which keeps it with its
  user, its directories and its transcript, and starts nothing of it but removes nothing either: the stop is owed
  (`runner.session.guest_stop_owed`, `OWED`) and carried out once the VM runs again
  (`subagents.controller.Subagents.stop_left`, ADR-088 amendment PR-5819).
- A guest that cannot be reached leaves the session `stopping`; the next reconcile run tries again.
- A main session released or cut here for a move ends `stopped` with `device_short` and its cut, whoever stops it
  (`sessions.moving.move_end`, ADR-631); every other `stopped` carries no reason.
"""

from __future__ import annotations

from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.sessions import moving, records
from agent_runner.sessions.env import SessionEnv
from agent_runner.vm import records as vm_records

OWED = (
    "UPDATE runner.session s SET guest_stop_owed = true WHERE s.id = %s AND s.depth > 0"
    " AND EXISTS (SELECT 1 FROM runner.vm v WHERE v.id = s.vm_id AND v.state <> 'deleted')"
)
"""Mark the guest stop of a child session as owed (module docstring): its VM exists and does not run, so its guest
still holds the session. A VM that is deleted took the session with its disk, and a main session is not marked."""


async def _control_stop(env: SessionEnv, session_id: str, vm_id: str | None = None) -> tuple[str, str | None]:
    """The guest control action `stop` for the session's VM (`vm_id`: on that VM instead): `(outcome, code)` with
    outcome `stopped` (confirmed, or the guest does not know the session), `absent` (no running VM), `refused` or
    `pending` (unreachable)."""
    if vm_id is None:
        async with env.transaction() as conn:
            session = await records.get(conn, session_id)
        vm_id = None if session is None else session.vm_id
    row = None if vm_id is None else await vm_records.get(env.db, vm_id)
    if row is None or row.state != "running":
        return "absent", None
    try:
        async with await env.client(row) as guest:
            await guest.control(session_id, "stop")
    except GuestRefused as exc:
        return ("stopped", None) if exc.error == "not_found" else ("refused", exc.error)
    except (GuestError, RunnerError) as exc:
        return "pending", exc.code
    return "stopped", None


async def stop_guest(env: SessionEnv, session_id: str, vm_id: str | None = None) -> str:
    """Stop the guest session whatever the local state (an interrupted or failed start whose agent may still run) -
    on `vm_id` when given (a start set up again elsewhere, HOT-42); returns the outcome (best effort: nobody waits for
    it)."""
    outcome, _code = await _control_stop(env, session_id, vm_id)
    env.line(f"guest_stop session_id={session_id} outcome={outcome}")
    return outcome


async def _stopped(env: SessionEnv, session_id: str, *, unasked: bool = False) -> None:
    """`stopped`, without a reason - except a main session released or cut here for a move (`moving.move_end`, the
    only source of the end's fields): it ends with `device_short` and, after a cut, `cut` and `prompt_event_id`,
    whoever stops it (the releaser, the sessions reconcile, a daemon after a restart). Its turn goes from the moves'
    memory (`Moves.turns`): the guest may never report the end. `unasked`: no guest was asked because its VM does not
    run, so the stop of a child in its guest is owed from this end on (`OWED`)."""
    async with env.transaction() as conn:
        moved = await moving.move_end(conn, env.context, session_id)
        reason = None if moved is None else moving.MOVED_END
        await records.advance(conn, env.outbox, session_id, "stopped", at=env.at(), reason=reason, extra=moved)
        if unasked:
            await conn.execute(OWED, (session_id,))
    moving.moves_of(env.context).turns.pop(session_id, None)


async def stop_session(env: SessionEnv, session_id: str, reason: str | None = None) -> bool:
    """Stop the session; True when it ended `stopped`, False when it is unknown, already ended or still `stopping`.
    `reason` is the reason of `stopping`; `stopped` carries none, except for a session released or cut for a move,
    which ends with `device_short` and its cut (ADR-631 sections 3 step 3 and 6 step 4; `_stopped`)."""
    async with env.transaction() as conn:
        await records.advance(conn, env.outbox, session_id, "stopping", at=env.at(), reason=reason)
        session = await records.get(conn, session_id)
    if session is None or session.state != "stopping":
        return False
    outcome, code = await _control_stop(env, session_id)
    if outcome == "refused":
        env.line(f"stop_refused session_id={session_id} error={code}")
        return False
    if outcome == "pending":
        env.line(f"stop_pending session_id={session_id} code={code}")
        return False
    await _stopped(env, session_id, unasked=outcome == "absent")
    env.line(f"stopped session_id={session_id}" + (" guest=absent" if outcome == "absent" else ""))
    return True
