"""Read scope of a session at call time (ADR-089 as amended by ADR-636, 03-api.md section 8.1 "Read scope",
04-crypto.md section 4.3).

A session's agent acts as the agent of its task (KONZEPT E-58): what it reads follows from the task, never from the
person whose prompt or typed text started the turn, evaluated against the verified membership log at the moment of
the call (`OrgBook`, never a cached answer of the hub). The person of the turn is still captured for the audit
(`QueryCall.actor_id`), and decides nothing.

- organization level (workgroup names, members of the org, org whiteboard): the owner is an active user of the org;
- the session's own workgroup (tasks, chat messages, workgroup and task whiteboards, operations, workgroup members):
  additionally the owner has explicit `read` or `write` access to it (`OrgState.explicit_access`; a session is never
  started for an owner who cannot write there);
- another workgroup W (`decide`): never (KONZEPT E-58 point 2C) - `forbidden` (`OWN_ONLY`) for every other W alike,
  so nothing is revealed. Reading another workgroup would hand every writer of the task what the owner may read.
  The one exception is a process analysis (the profile `analysis`, ADR-097), which reads figures of another workgroup
  W (`figures`): W exists in the log (archived allowed) and the owner has effective access to it (`OrgState.wg_access`:
  explicit access or the inherited read of an admin, ADR-058) - else `not_found` -, and this device holds W's key
  because it is assigned to W (else `unavailable` naming W and the admin's remedy, E-05). Figures are read with `read`
  access.

An owner who was removed from the org is `forbidden` for every read; one who lost the own workgroup access keeps the
organization level and is `forbidden` on the workgroup level. A device that cannot act for the org right now
(copy not verified, org stopped, decertified) or is no longer assigned to the session's workgroup answers
`unavailable`. Credentials are no workgroup and stay out of reach (ADR-058 section 1).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_runner.crypto.log.state import READ, USER, OrgState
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


class NotServed(ReadRefused):
    """Readable by the people but not by this device: it is not assigned to the workgroup (ADR-089 section 2). The
    sentence names the workgroup by `name`, by its ID while the name is not known."""

    def __init__(self, wg_id: str, name: str | None = None) -> None:
        super().__init__(
            "unavailable",
            f"This execution device does not serve workgroup {name or wg_id}; an admin of the organization can assign"
            " the device to that workgroup or to the whole organization.",
            wg_id=wg_id,
        )


NOT_MEMBER = ReadRefused("forbidden", "The task owner is no longer a member of this organization.")
NO_ACCESS = ReadRefused("forbidden", "The task owner has no access to this workgroup anymore.")
NOT_ACTING = ReadRefused("unavailable", "This device cannot read this organization right now. Try again later.")
OWN_ONLY = ReadRefused(
    "forbidden",
    "A session reads only its own workgroup and the organization level (workgroup names, members, the organization's"
    " whiteboard); another workgroup's content is read by a task in that workgroup.",
)
NO_WORKGROUP = ReadRefused("not_found", "There is no such workgroup you can read.")
ANALYSIS_PROFILE = "analysis"


class FiguresOnly(ReadRefused):
    """A session with the profile `analysis` reads another workgroup only as figures (ADR-097 section 7): usage,
    operations, metrics, audit counts and workgroup names, never tasks, chat, whiteboards, members or audit rows."""

    def __init__(self, wg_id: str) -> None:
        super().__init__(
            "forbidden",
            "A process analysis reads other workgroups only as figures; use get_usage, list_workgroup_operations,"
            " get_metrics or list_audit with group_by there, or start an ordinary task to read its content.",
            wg_id=wg_id,
        )


REACH_SENTENCE = (
    "This session's rights profile reads only its own {reach}; ask the session that started you or a person."
)


def decide(state: OrgState, *, device_id: str, own_wg: str, owner_id: str, wg_id: str, figures: bool = False) -> str:
    """The session's access (`read`/`write`) to workgroup `wg_id`, else `ReadRefused` (module docstring); `figures`:
    a figure read of a process analysis. The caller checked that the owner is an active user (`read_scope`)."""
    if wg_id == own_wg:
        access = state.explicit_access(owner_id, own_wg)
        if access is None:
            raise NO_ACCESS.at(wg_id)
        return access
    if not figures:
        raise OWN_ONLY.at(wg_id)
    if state.wg_access(owner_id, wg_id) is None:
        raise NO_WORKGROUP.at(wg_id)
    if not state.assigned(device_id, wg_id):
        raise NotServed(wg_id)
    return READ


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
    figures_only: bool = False
    """The session's profile is `analysis`: another workgroup is readable only by the figure reads (`FiguresOnly`)."""

    def outside_reach(self, wg_id: str, task_id: str | None = None) -> None:
        """`ReadRefused` forbidden for a workgroup or task beyond the profile's reach."""
        if self.reach != "all" and wg_id != self.wg_id:
            raise ReadRefused("forbidden", REACH_SENTENCE.format(reach="workgroup")).at(wg_id)
        if self.reach == "task" and task_id is not None and task_id != self.task_id:
            raise ReadRefused("forbidden", REACH_SENTENCE.format(reach="task")).at(wg_id)

    def require_workgroup(self) -> str:
        """The owner's access to the session's workgroup (`ReadRefused` forbidden without)."""
        return self.readable(self.wg_id)

    def readable(self, wg_id: str, *, figures: bool = False) -> str:
        """The session's access to workgroup `wg_id` (`decide`), within the profile's reach: the session's own
        workgroup; another one only for a session of the profile `analysis` and only for a read of figures (`figures`,
        else `FiguresOnly`)."""
        self.outside_reach(wg_id)
        access = decide(
            self.state,
            device_id=self.device_id,
            own_wg=self.wg_id,
            owner_id=self.owner_id,
            wg_id=wg_id,
            figures=self.figures_only,
        )
        if self.figures_only and not figures and wg_id != self.wg_id:
            raise FiguresOnly(wg_id)
        return access


def read_scope(
    context: Any, session: LocalSession, actor_id: str | None, reach: str = "all", profile: str | None = None
) -> ReadScope:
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
        figures_only=profile == ANALYSIS_PROFILE,
    )
