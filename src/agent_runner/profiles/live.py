"""The current rights profile of every running session in its guest (ADR-112 section 3).

A session's guest learns its profile with every start of the agent (`session_request.py`). A person may change the
profile of a running task - above all switch the orchestrator mode on or off - and the hub and the runner apply such a
change to every operation at once; the guest's PreToolUse hook, which withholds the tools, must learn it at once too.

`push(context)` runs after every stored `agent_profiles` section (`reconcile.py`): for each local session in a state in
which its guest holds it (`LIVE_STATES`) it sends the session's effective profile with `PUT /v1/sessions/{id}/profile`
when it differs from the last one sent (`Pushed`, kept on the daemon context; after a daemon restart every session gets
it once more, the route is idempotent). A guest before `guest_features.ORCHESTRATOR` knows no such route: a session of
the orchestrator mode there is ended (`hook_unavailable`) instead, because nothing would withhold its tools; any other
profile of such a guest takes effect at the next start, as before. A guest that cannot be reached is asked again in the
next run.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.operations.pipeline import existing
from agent_runner.orgs.db import session as store_session
from agent_runner.profiles import state
from agent_runner.profiles.model import Profile, orchestrating
from agent_runner.profiles.session_request import ORCHESTRATOR_REFUSED
from agent_runner.sessions import records
from agent_runner.sessions.events import fail
from agent_runner.sessions.stop import stop_guest
from agent_runner.subagents.guest_features import ORCHESTRATOR, current_guest
from agent_runner.vm import records as vm_records

ATTRIBUTE = "profiles_pushed"
LIVE_STATES = frozenset({"sandbox_ready", "agent_starting", "prompt_delivering", "working", "idle"})
"""The runner states of a session whose guest holds it with a started (or starting) agent."""


@dataclass
class Pushed:
    """The profile last sent to the guest of each session (by session ID; the value as sent, None for none)."""

    sent: dict[str, dict[str, Any] | None] = field(default_factory=dict)


def pushed(context: Any) -> Pushed:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Pushed):
        return found
    created = Pushed()
    setattr(context, ATTRIBUTE, created)
    return created


@dataclass(frozen=True)
class _Live:
    session: records.LocalSession
    profile: Profile | None
    current: bool
    """The session's guest takes a changed profile (`guest_features.ORCHESTRATOR`)."""

    @property
    def wire(self) -> dict[str, Any] | None:
        return None if self.profile is None else self.profile.as_json()


async def _live(env: Any) -> list[_Live]:
    found: list[_Live] = []
    async with store_session(env.db) as conn:
        for session in await records.listed(conn):
            if session.state not in LIVE_STATES or session.vm_id is None:
                continue
            profile = await state.effective(conn, session.id, session.parent_id)
            current = await current_guest(conn, session.vm_id, ORCHESTRATOR)
            found.append(_Live(session, profile, current))
    return found


async def push(context: Any) -> None:
    """Send every changed profile (module docstring)."""
    pipeline = existing(context)
    if pipeline is None:
        return
    env, memory = pipeline.env, pushed(context)
    live = await _live(env)
    for gone in set(memory.sent) - {item.session.id for item in live}:
        del memory.sent[gone]
    for item in live:
        sid = item.session.id
        if not item.current:
            if orchestrating(item.profile):
                await _end(env, sid)
            continue
        if sid in memory.sent and memory.sent[sid] == item.wire:
            continue
        if await _send(env, item):
            memory.sent[sid] = item.wire


async def _send(env: Any, item: _Live) -> bool:
    row = await vm_records.get(env.db, str(item.session.vm_id))
    if row is None:
        return False
    try:
        async with await env.client(row) as guest:
            await guest.put_profile(item.session.id, item.wire)
    except (GuestError, RunnerError) as exc:
        env.line(f"profile_push_retry session_id={item.session.id} code={getattr(exc, 'code', 'guest')}")
        return False
    env.line(f"profile_pushed session_id={item.session.id}")
    return True


async def _end(env: Any, session_id: str) -> None:
    """A session of the orchestrator mode on a guest that cannot withhold its tools ends (module docstring)."""
    env.line(f"orchestrator_guest_outdated session_id={session_id}")
    async with env.transaction() as conn:
        await fail(conn, env.outbox, session_id, ORCHESTRATOR_REFUSED, at=env.at())
    await stop_guest(env, session_id)


__all__ = ["LIVE_STATES", "Pushed", "push", "pushed"]
