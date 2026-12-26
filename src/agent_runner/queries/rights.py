"""Read scope of a session at call time (ADR-089 as amended by ADR-636, 03-api.md section 8.1 "Read scope",
04-crypto.md section 4.3).

A session's agent acts as the agent of its task (KONZEPT E-72): what it reads follows from the task, never from the
person whose prompt or typed text started the turn, evaluated against the verified membership log at the moment of
the call (`OrgBook`, never a cached answer of the hub). The person of the turn is still captured for the audit
(`QueryCall.actor_id`), and decides nothing.

- organization level (workgroup names, member and device names of either `list_members` scope, org whiteboard): the
  owner is an active user of the org, and the session's workgroup is not released to support now
  (`ReadScope.require_org`): while it is, support persons (ADR-096) write in its tasks, and the names sealed under the
  organization key, which they never hold, would reach them through any turn (`forbidden` `SUPPORT_RELEASED`;
  `get_context` then shows the organization, the workgroup and the owner by their IDs, `ReadScope.reads_org`);
- the session's own workgroup (tasks, chat messages, workgroup and task whiteboards, operations):
  additionally the owner has explicit `read` or `write` access to it (`OrgState.explicit_access`; a session is never
  started for an owner who cannot write there);
- another workgroup W (`decide`): never (KONZEPT E-72 point 2C) - `forbidden` (`OWN_ONLY`) for every other W alike,
  so nothing is revealed. Reading another workgroup would hand every writer of the task what the owner may read; this
  holds for a process analysis as well (ADR-097: it analyses its own workgroup and the organization level).

An owner who was removed from the org is `forbidden` for every read; one who lost the own workgroup access keeps the
organization level and is `forbidden` on the workgroup level. A device that cannot act for the org right now
(copy not verified, org stopped, decertified) or is no longer assigned to the session's workgroup answers
`unavailable`. Credentials are no workgroup and stay out of reach (ADR-058 section 1).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_runner.crypto.log.state import USER, OrgState
from agent_runner.orgs.book import book_for
from agent_runner.sessions.records import LocalSession


class ReadRefused(Exception):
    """A read that is not answered with content: tool error code, English sentence and the workgroup it concerned
    (`wg_id`, audited as `read_wg_id`; None on the organization level or before a workgroup was chosen)."""

    def __init__(self, error: str, message: str, *, wg_id: str | None = None) -> None:
        super().__init__(error)
        self.error = error
        self.message = message
        self.wg_id = wg_id

    def at(self, wg_id: str) -> ReadRefused:
        """The same refusal for the workgroup `wg_id`."""
        return ReadRefused(self.error, self.message, wg_id=wg_id)


NOT_MEMBER = ReadRefused("forbidden", "The task owner is no longer a member of this organization.")
NO_ACCESS = ReadRefused("forbidden", "The task owner has no access to this workgroup anymore.")
NOT_ACTING = ReadRefused("unavailable", "This device cannot read this organization right now. Try again later.")
OWN_ONLY = ReadRefused(
    "forbidden",
    "A session reads only its own workgroup and the organization level (workgroup names, members, the organization's"
    " whiteboard); another workgroup's content is read by a task in that workgroup.",
)
SUPPORT_RELEASED = ReadRefused(
    "forbidden",
    "This workgroup is released to support, so its sessions read only this workgroup, not the organization level"
    " (workgroup names, members, the organization's whiteboard), until the release ends.",
)

SUBAGENT_NEXT = (
    "do the work that needs none of it, then report this refusal and the work you completed to the session that"
    " started you; never ask a person"
)
"""What a subagent does after a refusal for a right it lacks (ADR-2194 decision 2.3, #2310): it reports to its main
agent, which decides; it asks no person."""
MAIN_NEXT = (
    "do the work that needs none of it first, then record an open step for the person with person.request and the reason"
    " missing_access"
)
"""What a main session does after a refusal for a right it lacks (ADR-2911): its independent work first, then an open
step with the reason `missing_access`."""


def refused_next(depth: int) -> str:
    """What the session of `depth` does after a refusal for a right it lacks: `SUBAGENT_NEXT` below the main session,
    else `MAIN_NEXT`."""
    return SUBAGENT_NEXT if depth > 0 else MAIN_NEXT


REACH_SENTENCE = (
    "This session's rights profile reads only its own {reach}. A subagent does the work that needs none of it, then"
    " reports this refusal and the work it completed to the session that started it and asks no person; a main session"
    " does the work that needs none of it first, then records an open step for the person with person.request and the"
    " reason missing_access."
)
"""The refusal of a read beyond the profile's reach. The reads that refuse it (`ReadScope.outside_reach`,
`profiles.check.read_refusal`) know no depth of the session, so the sentence names both (#2310)."""


def decide(state: OrgState, *, own_wg: str, owner_id: str, wg_id: str) -> str:
    """The session's access (`read`/`write`) to workgroup `wg_id`, else `ReadRefused` (module docstring). The caller
    checked that the owner is an active user (`read_scope`)."""
    if wg_id != own_wg:
        raise OWN_ONLY.at(wg_id)
    access = state.explicit_access(owner_id, own_wg)
    if access is None:
        raise NO_ACCESS.at(wg_id)
    return access


@dataclass(frozen=True)
class ReadScope:
    """What the session may read now: the verified org state, the owner, the person of the read's turn (for the
    audit) and the owner's access to the session's workgroup."""

    org_id: str
    wg_id: str
    owner_id: str
    state: OrgState
    excluded: frozenset[str]
    access: str | None
    """Explicit `read`/`write` of the owner on the session's workgroup (`OrgState.explicit_access`), None without."""
    device_id: str
    actor_id: str | None
    """The person of the read's turn, for the audit only (None: unknown)."""
    task_id: str = ""
    reach: str = "all"
    """The reach of the session's rights profile (ADR-094 section 3): `workgroup` and `task` read no other workgroup,
    `task` no other task (`outside_reach`)."""

    def outside_reach(self, wg_id: str, task_id: str | None = None) -> None:
        """`ReadRefused` forbidden for a workgroup or task beyond the profile's reach."""
        if self.reach != "all" and wg_id != self.wg_id:
            raise ReadRefused("forbidden", REACH_SENTENCE.format(reach="workgroup")).at(wg_id)
        if self.reach == "task" and task_id is not None and task_id != self.task_id:
            raise ReadRefused("forbidden", REACH_SENTENCE.format(reach="task")).at(wg_id)

    def require_org(self) -> None:
        """The organization level (module docstring): `ReadRefused` forbidden while the session's workgroup is released
        to support (ADR-096), whoever started the turn."""
        if self.state.support_release(self.wg_id) is not None:
            raise SUPPORT_RELEASED

    def reads_org(self) -> bool:
        """Whether the organization level is readable (`require_org` without its refusal)."""
        try:
            self.require_org()
        except ReadRefused:
            return False
        return True

    def require_workgroup(self) -> str:
        """The owner's access to the session's workgroup (`ReadRefused` forbidden without)."""
        return self.readable(self.wg_id)

    def readable(self, wg_id: str) -> str:
        """The session's access to workgroup `wg_id` (`decide`), within the profile's reach: only its own workgroup."""
        self.outside_reach(wg_id)
        return decide(self.state, own_wg=self.wg_id, owner_id=self.owner_id, wg_id=wg_id)


def read_scope(context: Any, session: LocalSession, actor_id: str | None, reach: str = "all") -> ReadScope:
    """The read scope of `session` now for a read of the turn of `actor_id` (audit only, module docstring);
    `ReadRefused` when the session may read nothing."""
    book = book_for(context)
    log = book.log(session.org_id)
    if log is None or not log.state.assigned(book.device_id, session.wg_id):
        raise NOT_ACTING
    state = log.state
    owner = None if session.owner_id is None else state.member(session.owner_id)
    if owner is None or owner.kind != USER:
        raise NOT_MEMBER
    return ReadScope(
        org_id=session.org_id,
        wg_id=session.wg_id,
        owner_id=owner.id,
        state=state,
        excluded=book.excluded(session.org_id),
        access=state.explicit_access(owner.id, session.wg_id),
        device_id=book.device_id,
        actor_id=actor_id,
        task_id=session.task_id,
        reach=reach,
    )
