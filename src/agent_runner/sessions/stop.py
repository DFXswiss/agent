"""Stop of a session (05-runner.md sections 6.3 and 3.5, 03-api.md sections 6.1 and 7.1).

`stop_session(env, session_id, reason=None)`: `stopping` (with the reason, e.g. `unassigned`), then the guest control
action `stop` (`systemctl stop agent-session-<id>`: SIGTERM, 10 s, SIGKILL; tmux window closed), then `stopped`.
The guest journals `stopping`/`stopped` as well; `records.advance` makes each one transition only.

- A session whose VM is not running (stopped, deleted) or whose guest does not know it (`not_found`) cannot run any
  more: it becomes `stopped` at once.
- A guest that cannot be reached leaves the session `stopping`; the next reconcile run tries again.
"""

from __future__ import annotations

from collections.abc import Mapping

from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.sessions import moving, records
from agent_runner.sessions.env import SessionEnv
from agent_runner.vm import records as vm_records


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


async def _stopped(
    env: SessionEnv, session_id: str, reason: str | None = None, extra: Mapping[str, object] | None = None
) -> None:
    """`stopped`; a main session released or cut for a move (`moving.move_end`) ends with `device_short` and its cut
    whoever stops it - the releaser, the sessions reconcile (a session the hub no longer wants or asks to stop) or a
    daemon after a restart - unless the caller names the end's fields itself."""
    async with env.transaction() as conn:
        moved = None if extra is not None else await moving.move_end(conn, env.context, session_id)
        if moved is not None:
            reason, extra = moving.MOVED_END, moved
        await records.advance(conn, env.outbox, session_id, "stopped", at=env.at(), reason=reason, extra=extra)


async def stop_session(
    env: SessionEnv,
    session_id: str,
    reason: str | None = None,
    *,
    ended: str | None = None,
    extra: Mapping[str, object] | None = None,
) -> bool:
    """Stop the session; True when it ended `stopped`, False when it is unknown, already ended or still `stopping`.
    `ended` is the reason of the `stopped` transition; without it `stopped` carries none. `extra` are further fields of
    that transition. A session released or cut for a move ends with `device_short` and its cut (`cut`,
    `prompt_event_id`, ADR-631 sections 3 step 3 and 6 step 4) in any case (`_stopped`, `moving.move_end`)."""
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
    await _stopped(env, session_id, ended, extra)
    env.line(f"stopped session_id={session_id}" + (" guest=absent" if outcome == "absent" else ""))
    return True
