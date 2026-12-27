"""Request amender of the profiles area (`sessions.extensions`, `<area>/session_request.py:AMENDERS`; ADR-094
section 3): every session start carries the session's effective rights profile.

- `profile` of `POST /v1/sessions` (guest 0.4.0 and later, `PROFILE_GUEST`): the guest does not offer the tools the
  profile excludes and records an operation of another type as locally rejected. An older guest gets no field (its
  contract is closed); the runner and the hub still check every request. What the hub decided a device applies beyond
  the types (`withheld_tools`, `brief`; rule E-76, ADR-1012 section 2) goes only to a guest with the change
  `ADR-1012-tools` (`PROFILE_TOOLS`) or to a new VM; an older guest gets the profile without them and decides by the
  name as before (a guest with `ADR-1012-guest` withholds the file tools of `task_orchestrator` and gives its brief, one
  before it does neither - the hub and the runner still refuse every type outside the profile).
- one line of the harness context for every guest: the profile, its types and reach, and what the session does after a
  refusal instead of looking for another way - a subagent reports to the session that started it, a main session asks
  the person last (`queries.rights.refused_next`, #2310). A guest with the change HARNESS-CORE gets a short line with
  the profile and its reach: its rules list the types and say what follows a refusal. Without a profile nothing is
  added.
- the amender runs for every start of the agent, also for a resume on the session's own VM (`on_resume`, ADR-320 §3):
  before, such a resume sent no profile and the guest forgot it - the hosted orchestrator, kept across every pause
  (ADR-320 section 4), then wrote files again after its first pause.
"""

from __future__ import annotations

from typing import Any

from agent_runner.orgs.db import session as store_session
from agent_runner.profiles import state
from agent_runner.profiles.model import RIGHTS, Profile
from agent_runner.queries.rights import refused_next
from agent_runner.sessions.extensions import RequestAmender
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import guest_features

PROFILE_GUEST = (0, 4, 0)
PROFILE_TOOLS = guest_features.Change("ADR-1012-tools")
"""The guest change that applies `withheld_tools` and `brief` of the profile (module docstring)."""
_QUERY = "SELECT g.guest_version FROM runner.vm v JOIN runner.golden g ON g.version = v.golden_version WHERE v.id = %s"


def knows_profiles(guest_version: str | None) -> bool:
    """`guest_version` is at least `PROFILE_GUEST` (`guest_features.knows`, where the version gates are closed)."""
    return guest_features.knows(guest_version, PROFILE_GUEST)


def harness_line(profile: Profile, depth: int, *, short: bool = False) -> str:
    """The harness line of the profile, `short` for a guest with the change HARNESS-CORE; in the former one a right
    (`browser.input`, ADR-912) is named apart from the requestable types, since no session requests it."""
    if short:
        return f"- Rights profile: {profile.name}; reads: {profile.reads}."
    # ADR-2194, #2310: a refusal of the profile is a missing right (reason `missing_access`); the work that needs none
    # of it comes first, then a subagent reports to the session that started it and a main session asks the person
    rights = sorted(item for item in profile.operations if item in RIGHTS)
    types = ", ".join(sorted(item for item in profile.operations if item not in RIGHTS)) or "none"
    named = f" Rights (used by tools, never requested): {', '.join(rights)}." if rights else ""
    return (
        f"Rights profile: {profile.name}. Operation types this session may request: {types}.{named}"
        f" Reads: {profile.reads}. Anything else is refused by the platform: {refused_next(depth)}, instead of looking"
        " for another way."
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
        applied = await guest_features.current_guest(conn, session.vm_id, PROFILE_TOOLS)
        short = await guest_features.current_guest(conn, session.vm_id, guest_features.HARNESS_CORE)
    if session.vm_id is None or knows_profiles(version):
        request["profile"] = profile.for_guest(applied=applied)
    harness = request["harness"]
    harness["context_markdown"] = (
        str(harness["context_markdown"]).rstrip("\n") + "\n" + harness_line(profile, session.depth, short=short)
    )


AMENDERS = [RequestAmender("profiles.profile", amend, on_resume=True)]
