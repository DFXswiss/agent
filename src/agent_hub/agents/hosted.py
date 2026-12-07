"""The user's hosted orchestrator (ADR-320; 11-agent-access.md section 11a).

The hosted orchestrator is a task of the user in the user's private organization whose main session is the user's
main orchestrator on a platform device (ADR-082 sections 6 and 9.6). It is the same session orchestrator as the one a
user makes by hand; what is new here:

- **Exactly one per user** (`hub.hosted_orchestrator`, primary key `user_id`): `POST /v1/tasks` with `orchestrator:
  true` creates it (`check_new` before the insert, `mark` in the same transaction); a second one is `409 id_conflict`
  while the first task is not closed, a closed one is replaced. Only in the user's private organization (private,
  founded by the user, the user its only active user member; else `409 orchestrator_unavailable` with reason
  `not_private`), never together with an analysis or as a captured task (`400 request_invalid` `/orchestrator`).
- **Its fixed profile**: the task's snapshot is the built-in `orchestrator` (`profiles.model`), set at the creation and
  never changed or cleared afterwards (`locked`: `403 forbidden` with reason `orchestrator`, also for the user's agent).
- **No extra gesture** (decision of the owner, ADR-320 section 2): the confirmation of a pairing of this task's session
  needs the browser session of the user, not the pairing-tagged login (`skip_gesture`); the hub still checks
  everything else of ADR-082 (the person's browser session, the task owner, the private organization, the platform
  device, the device's signature over the keys, the user's signature over the handover).
- **Kept across a pause** (ADR-320 section 4): a suspend of its session does not revoke its orchestrator
  (`keeps_on_suspend`); the keys stay in the VM, which is stopped and kept, or move with the session sealed under the
  user's credential key. Stopped and failed still revoke.
- **`view`** (`GET /v1/me/orchestrator`): the task, its newest main session and the orchestrator agent of that
  session, for the menu entry "Orchestrator", with its **`status`** (`status`, ADR-320 section 1a): the phase the hub
  computes from these rows - the page and the agent tool show it as it is and derive nothing themselves, so a
  suspended session is never shown as starting (2026-12-04: the page said "Orchestrator wird gestartet" for two days
  while the session was paused for model quota).
- **`newest_main_device`**: the device of that newest main session, where the Telegram channel of the user runs
  (`agent_hub.telegram`, the device request `telegram.link`).

The rule "exactly one per user" belongs to the hosted offer only and lives only in `check_new` and its table: an
ordinary task of the same user and a pairing of another of its sessions by hand (ADR-082) never meet it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import orchestrator, store
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.sessions.derive import DEVICE_FAILED, INTERRUPTED_SQL

Connection = psycopg.Connection[Any]

_PRIVATE = (
    "SELECT o.private AND o.created_by = %(user)s AND NOT EXISTS (SELECT 1 FROM hub.org_member m"
    " WHERE m.org_id = o.id AND m.kind = 'user' AND m.removed_seq IS NULL AND m.principal_id <> %(user)s)"
    " FROM hub.org o JOIN hub.wg w ON w.org_id = o.id WHERE w.id = %(wg)s"
)


def check_new(connection: Connection, user: UUID, wg_id: UUID) -> None:
    """A new hosted orchestrator of `user` in the workgroup `wg_id` (module docstring): `409 orchestrator_unavailable`
    (`not_private`) outside the user's private organization, `409 id_conflict` while another one is not closed. Two
    creations of one user are serialised (the user's pairing lock), so exactly one wins."""
    store.lock_user(connection, user)
    # the workgroup exists: the caller checked `wg:write` on it
    private = cast(tuple[bool], connection.execute(_PRIVATE, {"user": user, "wg": wg_id}).fetchone())
    if not private[0]:
        raise HubError(orchestrator.UNAVAILABLE, detail={"reason": "not_private"})
    current = connection.execute(
        "SELECT t.state FROM hub.hosted_orchestrator h JOIN hub.task t ON t.id = h.task_id"
        " WHERE h.user_id = %s FOR UPDATE OF h",
        (user,),
    ).fetchone()
    if current is not None and current[0] != "closed":
        raise HubError("id_conflict")


def mark(connection: Connection, user: UUID, task_id: UUID, now: datetime) -> None:
    """Record `task_id` as the user's hosted orchestrator (after `check_new`, in the creating transaction)."""
    connection.execute(
        "INSERT INTO hub.hosted_orchestrator (user_id, task_id, created_at) VALUES (%s, %s, %s)"
        " ON CONFLICT (user_id) DO UPDATE SET task_id = EXCLUDED.task_id, created_at = EXCLUDED.created_at",
        (user, task_id, now),
    )


NEWEST_MAIN = " AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1"
"""The newest main session of a task (`view` and `newest_main_device` name the same session)."""


def newest_main_device(connection: Connection, user: UUID) -> UUID | None:
    """The device of the newest main session of the user's hosted orchestrator (the session `view` names), None
    without a hosted orchestrator, without a main session or before the session has a device. The Telegram channel
    runs there (its status, `agent_hub.telegram`, and the link request `telegram.link`, `agent_hub.requests.store`)."""
    row = connection.execute(
        "SELECT s.device_id FROM hub.hosted_orchestrator h JOIN hub.session s ON s.task_id = h.task_id"
        f" WHERE h.user_id = %s{NEWEST_MAIN}",
        (user,),
    ).fetchone()
    return None if row is None else cast(UUID | None, row[0])


def is_hosted_task(connection: Connection, task_id: UUID) -> bool:
    """Whether the task is the hosted orchestrator of its owner."""
    row = connection.execute("SELECT 1 FROM hub.hosted_orchestrator WHERE task_id = %s", (task_id,)).fetchone()
    return row is not None


def is_hosted_session(connection: Connection, session_id: UUID) -> bool:
    """Whether the session is a main session of a hosted orchestrator's task."""
    row = connection.execute(
        "SELECT 1 FROM hub.session s JOIN hub.hosted_orchestrator h ON h.task_id = s.task_id"
        " WHERE s.id = %s AND s.depth = 0",
        (session_id,),
    ).fetchone()
    return row is not None


def locked(connection: Connection, task_id: UUID) -> None:
    """`403 forbidden` (reason `orchestrator`): the profile of a hosted orchestrator's task never changes."""
    if is_hosted_task(connection, task_id):
        raise HubError("forbidden", detail={"reason": "orchestrator"})


def skip_gesture(connection: Connection, user: UUID, pairing_id: UUID) -> bool:
    """Whether the confirmation of `pairing_id` by the user's browser session needs no pairing-tagged login: an open
    pairing of a main session of the user's own hosted orchestrator (module docstring)."""
    row = connection.execute(
        "SELECT 1 FROM hub.agent a JOIN hub.session s ON s.id = a.session_id"
        " JOIN hub.hosted_orchestrator h ON h.task_id = s.task_id"
        " WHERE a.id = %s AND h.user_id = %s AND s.owner_id = %s AND s.depth = 0",
        (pairing_id, user, user),
    ).fetchone()
    return row is not None


def keeps_on_suspend(connection: Connection, session_id: UUID) -> bool:
    """Whether a suspend of the session keeps its orchestrator (a hosted orchestrator's main session)."""
    return is_hosted_session(connection, session_id)


STARTING = frozenset(
    {"requested", "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering", "resuming"}
)
"""The states of a main session on its way to run (the start chain and a resume)."""
ENDED = frozenset({"stopped", "failed"})
CREDIT = frozenset({"credit_exhausted", "budget_exceeded"})
"""Pause reasons only new credit ends: a prompt would wait as well (`billing.pause`), so no resume is offered."""
QUOTA = "model_quota_exhausted"


@dataclass(frozen=True)
class Status:
    """What the page "Orchestrator" and the agent tool show (`status` of `view`, ADR-320 section 1a): the phase, the
    step of a start, since when, the reason, when a pause ends by itself and whether a prompt resumes it now."""

    phase: str
    since: datetime
    step: str | None = None
    reason: str | None = None
    until: datetime | None = None
    resumable: bool = False
    prompt_waiting: bool = False

    def as_json(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "step": self.step,
            "since": format_time(self.since),
            "reason": self.reason,
            "until": None if self.until is None else format_time(self.until),
            "resumable": self.resumable,
            "prompt_waiting": self.prompt_waiting,
        }


@dataclass(frozen=True)
class Facts:
    """The rows `status` judges: the task and its newest main session (None without one)."""

    task_state: str
    task_reason: str | None
    task_since: datetime
    session_state: str | None = None
    session_reason: str | None = None
    session_since: datetime | None = None
    wait_until: datetime | None = None
    agent_state: str | None = None
    interrupted: bool = False
    """The session's device failed and the platform continues it there or on another device (ADR-087)."""
    prompt_waiting: bool = False
    """A prompt of the task waits undelivered for the session (`sessions.prompts.holders`)."""


def status(facts: Facts, now: datetime) -> Status:
    """The state of the hosted orchestrator (module docstring, ADR-320 section 1a), computed here and never in a client:

    - `closed`: its task is closed; the page sets up a new one;
    - `ended`: no main session, or it `stopped`/`failed` (`reason`: its failure reason); a prompt starts a new one;
    - `stopping`: the session is being stopped; nothing to do until it ended;
    - `waiting`: the session's device failed (`reason` `device_failed`); the platform continues it by itself;
    - `starting`: a session on its way (`step`: the session state; `reason`: the task's waiting reason while it is
      scheduled, e.g. `capacity_exhausted`);
    - `paused`: the session is suspended (`reason`: the pause reason, null for an idle suspend; `until`: when a quota
      pause ends by itself);
    - `connecting`: the session runs and its agent is not active yet (the page approves it in the background);
    - `running`: the session runs and its agent is active.

    `resumable`: a prompt of the user continues it now - always an ended one (its prompt starts a new main session; a
    stopped session's undelivered prompts move to it, a failed one keeps them for "Retry", `sessions.prompts`, and
    neither is delivered by itself), and a paused one unless only new credit ends the pause (`CREDIT`),
    the quota is still used up (`until` ahead) or **a prompt already waits for it** (`prompt_waiting`, reported for a
    session that has not ended: the page never sends a second one). A quota pause whose `until` has passed, or that the
    runner reported ended (`wait_until` cleared, the reason stays until the next transition), is resumable: the runner
    ends the pause at that time and then delivers the waiting prompt - an idle session paused for quota stays suspended
    until its next prompt (`agent_runner.model.fallback`), so that prompt is what continues it."""
    session = facts.session_state
    if facts.task_state == "closed":
        return Status("closed", facts.task_since)
    if session is None:
        return Status("ended", facts.task_since, resumable=True)
    since = facts.session_since or facts.task_since
    if session in ENDED:
        # a prompt an ended session holds is never delivered by itself (a failed one keeps it for "Retry", a stopped one
        # hands it to the main session the next follow-up starts): the page's prompt starts that new main session
        return Status("ended", since, reason=facts.session_reason, resumable=True)
    if facts.interrupted:
        return Status("waiting", since, reason=DEVICE_FAILED, prompt_waiting=facts.prompt_waiting)
    return _live(facts, session, since, now)


def _live(facts: Facts, session: str, since: datetime, now: datetime) -> Status:
    """`status` of a session that has not ended and is not interrupted."""
    waiting = facts.prompt_waiting
    if session == "stopping":
        return Status("stopping", since, prompt_waiting=waiting)
    if session in STARTING:
        scheduled = facts.task_reason if facts.task_state == "scheduling" else None
        return Status("starting", since, step=session, reason=scheduled, prompt_waiting=waiting)
    if session == "suspended":
        reason = facts.session_reason
        until = facts.wait_until if reason == QUOTA else None
        ahead = until is not None and until > now
        resumable = reason not in CREDIT and not ahead and not waiting
        return Status("paused", since, reason=reason, until=until, resumable=resumable, prompt_waiting=waiting)
    return Status("running" if facts.agent_state == "active" else "connecting", since, prompt_waiting=waiting)


def view(connection: Connection, user: UUID, now: datetime) -> dict[str, Any]:
    """`GET /v1/me/orchestrator`: `{orchestrator: null}` without one, else the task, its newest main session, the
    newest orchestrator agent of that session (`state` as the agent list shows it) and the computed `status`."""
    row = connection.execute(
        "SELECT t.id, t.org_id, t.wg_id, t.state, h.created_at, t.state_reason, t.state_at"
        " FROM hub.hosted_orchestrator h JOIN hub.task t ON t.id = h.task_id WHERE h.user_id = %s",
        (user,),
    ).fetchone()
    if row is None:
        return {"orchestrator": None}
    task_id, org_id, wg_id, task_state, created_at, task_reason, task_since = row
    # the watchdog's "since" and the prompt routing import the session transitions, which import this module
    from agent_hub.failover.watchdog import SINCE_SQL  # noqa: PLC0415
    from agent_hub.sessions import prompts  # noqa: PLC0415

    session = connection.execute(
        f"SELECT s.id, s.state, s.device_id, s.state_reason, s.wait_until, COALESCE({SINCE_SQL}, s.created_at),"
        f" {INTERRUPTED_SQL} FROM hub.session s WHERE s.task_id = %s{NEWEST_MAIN}",
        (task_id,),
    ).fetchone()
    held = prompts.holders(prompts.routing(connection, [task_id]))
    waiting = session is not None and any(item.session_id == str(session[0]) for _prompt, item in held.values())
    agent = None
    facts = Facts(task_state, task_reason, task_since, prompt_waiting=waiting)
    if session is not None:
        found = connection.execute(
            "SELECT id, state, expires_at FROM hub.agent WHERE session_id = %s AND user_id = %s"
            " ORDER BY created_at DESC, id DESC LIMIT 1",
            (session[0], user),
        ).fetchone()
        if found is not None:
            agent = {"agent_id": str(found[0]), "state": store.public_state(found[1], found[2], now)}
        facts = Facts(
            task_state,
            task_reason,
            task_since,
            session_state=session[1],
            session_reason=session[3],
            session_since=session[5],
            wait_until=session[4],
            agent_state=None if agent is None else agent["state"],
            interrupted=bool(session[6]),
            prompt_waiting=waiting,
        )
    return {
        "orchestrator": {
            "task_id": str(task_id),
            "org_id": str(org_id),
            "wg_id": str(wg_id),
            "task_state": task_state,
            "created_at": format_time(created_at),
            "session": None
            if session is None
            else {
                "session_id": str(session[0]),
                "state": session[1],
                "device_id": None if session[2] is None else str(session[2]),
            },
            "agent": agent,
            "status": status(facts, now).as_json(),
        }
    }
