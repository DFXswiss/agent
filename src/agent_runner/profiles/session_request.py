"""Request amender of the profiles area (`sessions.extensions`, `<area>/session_request.py:AMENDERS`; ADR-094
section 3): every session start carries the session's effective rights profile.

- `profile` of `POST /v1/sessions` (guest 0.4.0 and later, `PROFILE_GUEST`): the guest does not offer the tools the
  profile excludes and records an operation of another type as locally rejected. An older guest gets no field (its
  contract is closed); the runner and the hub still check every request.
- one line of the harness context for every guest: the profile, its types and reach, and the rule to ask instead of
  looking for another way. Without a profile nothing is added.
- the orchestrator mode (ADR-112 section 3): only a guest from `ORCHESTRATOR_GUEST` withholds every tool but the
  platform's reads and `request_operation`, so a session of the mode never starts on an older one: the start fails
  `hook_unavailable` (the session's VM is replaced by a current golden in time; the person sees the reason).
- the amender runs for every start of the agent, also for a resume on the session's own VM (`on_resume`): before,
  such a resume sent no profile and the guest forgot it.
"""

from __future__ import annotations

import re
from typing import Any

from agent_runner.orgs.db import session as store_session
from agent_runner.profiles import state
from agent_runner.profiles.model import Profile, orchestrating
from agent_runner.sessions.extensions import RequestAmender
from agent_runner.sessions.records import LocalSession
from agent_runner.sessions.start import StartFailed
from agent_runner.subagents.guest_features import ORCHESTRATOR as ORCHESTRATOR_GUEST

PROFILE_GUEST = (0, 4, 0)
ORCHESTRATOR_REFUSED = "hook_unavailable"
"""The failure reason of a session of the orchestrator mode on a guest that cannot keep it (ADR-112 section 3)."""
_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")
_QUERY = "SELECT g.guest_version FROM runner.vm v JOIN runner.golden g ON g.version = v.golden_version WHERE v.id = %s"


def knows_profiles(guest_version: str | None, version: tuple[int, int, int] = PROFILE_GUEST) -> bool:
    match = None if guest_version is None else _VERSION_RE.match(guest_version)
    if match is None:
        return False
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))) >= version


def harness_line(profile: Profile, depth: int) -> str:
    who = "the session that started you" if depth > 0 else "the person who gave the instruction"
    types = ", ".join(sorted(profile.operations)) or "none"
    return (
        f"Rights profile: {profile.name}. Operation types this session may request: {types}. Reads: {profile.reads}."
        f" Anything else is refused by the platform; ask {who} instead of looking for another way."
    )


async def amend(context: Any, session: LocalSession, request: dict[str, Any]) -> None:
    async with store_session(context.pool) as conn:
        profile = await state.effective(conn, session.id, session.parent_id)
        if profile is None:
            return
        version = None
        if session.vm_id is not None:
            cursor = await conn.execute(_QUERY, (session.vm_id,))
            row = await cursor.fetchone()
            version = None if row is None else str(row[0])
    if orchestrating(profile) and session.vm_id is not None and not knows_profiles(version, ORCHESTRATOR_GUEST):
        raise StartFailed(ORCHESTRATOR_REFUSED)
    if session.vm_id is None or knows_profiles(version):
        request["profile"] = profile.as_json()
    harness = request["harness"]
    harness["context_markdown"] = (
        str(harness["context_markdown"]).rstrip("\n") + "\n" + harness_line(profile, session.depth)
    )


AMENDERS = [RequestAmender("profiles.profile", amend, on_resume=True)]
