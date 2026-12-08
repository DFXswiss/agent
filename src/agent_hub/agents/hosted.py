"""The user's hosted orchestrators (ADR-320, ADR-432 section 7; 11-agent-access.md section 11a).

A hosted orchestrator is a task of the user in the user's private organization whose main session is one of the user's
orchestrators on a platform device (ADR-082 sections 6 and 9.6). It is the same session orchestrator as the one a user
makes by hand; what is new here:

- **Any number per user** (`hub.hosted_orchestrator_task`, one row per task, ADR-432 section 7; read together with the
  table of 0053 through `hosted_rows.ROWS`): `POST /v1/tasks` with `orchestrator: true` creates one more (`check_new`
  before the insert, `mark` in the same transaction); it replaces none of the others. The table of 0053
  (`hub.hosted_orchestrator`, one row per user) keeps naming the newest one for the hub code of the previous release
  during a rollout. Each gets a `number`, the smallest that no open one of the user holds, so the
  web names them "Orchestrator", "Orchestrator 2", ... (the title itself is sealed by the browser, the hub never reads
  it). Only in the user's private organization (private, founded by the user, the
  user its only active user member; else `409 orchestrator_unavailable` with reason `not_private`), never together with
  an analysis or as a captured task (`400 request_invalid` `/orchestrator`). Closing one is closing its task: its
  session ends, its agent is revoked (`session_ended`), the others stay as they are.
- **Its fixed profile**: the task's snapshot is the built-in `orchestrator` (`profiles.model`), set at the creation and
  never changed or cleared afterwards (`locked`: `403 forbidden` with reason `orchestrator`, also for the user's agent;
  the snapshot comes only with this creation, never by a change of a task's profile, and the task's own snapshot
  decides the lock).
- **No extra gesture** (decision of the owner, ADR-320 section 2): the confirmation of a pairing of the session of one
  of these tasks needs the browser session of the user, not the pairing-tagged login (`skip_gesture`); the hub still
  checks everything else of ADR-082 (the person's browser session, the task owner, the private organization, the
  platform device, the device's signature over the keys, the user's signature over the handover).
- **Kept across a pause** (ADR-320 section 4): a suspend of its session does not revoke its orchestrator
  (`keeps_on_suspend`); the keys stay in the VM, which is stopped and kept, or move with the session sealed under the
  user's credential key. Stopped and failed still revoke.
- **`view`** (`GET /v1/me/orchestrator`): every hosted orchestrator of the user whose task is not closed, newest first
  (at most `LISTED`; a longer list adds `truncated: true`), each with its number, its task, its newest main session,
  that session's newest orchestrator agent and its **`status`** (ADR-320 section 1a): the phase the hub computes from
  these rows - the page and the agent tool show it as it is and derive nothing themselves, so a suspended session is
  never shown as starting (2026-12-04: the page said "Orchestrator wird gestartet" for two days while the session was
  paused for model quota). `orchestrator` names the newest of them for clients before ADR-432 section 7.
- **`newest_main`** and **`newest_main_device`**: the Telegram channel runs in the newest main session of the user's
  newest hosted orchestrator - the first row of `view` (`orchestrator`) - on its device (`agent_hub.telegram`, the
  device request `telegram.link`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import orchestrator, store
from agent_hub.agents.hosted_rows import ROWS
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.profiles.model import ORCHESTRATOR
from agent_hub.sessions.derive import DEVICE_FAILED, INTERRUPTED_SQL

Connection = psycopg.Connection[Any]

LISTED = 100
"""The most hosted orchestrators `view` names (the newest ones whose task is not closed; more: `truncated`)."""

_PRIVATE = (
    "SELECT o.private AND o.created_by = %(user)s AND NOT EXISTS (SELECT 1 FROM hub.org_member m"
    " WHERE m.org_id = o.id AND m.kind = 'user' AND m.removed_seq IS NULL AND m.principal_id <> %(user)s)"
    " FROM hub.org o JOIN hub.wg w ON w.org_id = o.id WHERE w.id = %(wg)s"
)

_OPEN_NUMBERS = (
    "SELECT h.number FROM hub.hosted_orchestrator_task h JOIN hub.task t ON t.id = h.task_id"
    " WHERE h.user_id = %s AND t.state <> 'closed'"
)

_ROLLOUT = (
    "SELECT o.task_id, o.created_at FROM hub.hosted_orchestrator o WHERE o.user_id = %s"
    " AND NOT EXISTS (SELECT 1 FROM hub.hosted_orchestrator_task n WHERE n.task_id = o.task_id)"
)

_INSERT = "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, %s)"


def _view_sql() -> str:
    """The rows of `view`: each hosted orchestrator with its task, the task's newest main session (with what `status`
    judges) and that session's newest orchestrator agent."""
    # the watchdog's "since" imports the session transitions, which import this module
    from agent_hub.failover.watchdog import SINCE_SQL  # noqa: PLC0415

    return (
        "SELECT t.id, t.org_id, t.wg_id, t.state, h.created_at, h.number, t.state_reason, t.state_at,"
        " s.id, s.state, s.device_id, s.state_reason, s.wait_until, s.since, s.interrupted,"
        " a.id, a.state, a.expires_at, a.last_used_at"
        f" FROM {ROWS} h JOIN hub.task t ON t.id = h.task_id"
        " LEFT JOIN LATERAL (SELECT s.id, s.state, s.device_id, s.state_reason, s.wait_until,"
        f" COALESCE({SINCE_SQL}, s.created_at) AS since, {INTERRUPTED_SQL} AS interrupted FROM hub.session s"
        " WHERE s.task_id = t.id AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1) s ON true"
        " LEFT JOIN LATERAL (SELECT id, state, expires_at, last_used_at FROM hub.agent"
        " WHERE session_id = s.id AND user_id = h.user_id ORDER BY created_at DESC, id DESC LIMIT 1) a ON true"
        " WHERE h.user_id = %s AND t.state <> 'closed'"
        " ORDER BY h.created_at DESC, h.task_id DESC LIMIT %s"
    )


def check_new(connection: Connection, user: UUID, wg_id: UUID) -> None:
    """A new hosted orchestrator of `user` in the workgroup `wg_id` (module docstring): `409 orchestrator_unavailable`
    (`not_private`) outside the user's private organization. The user's other hosted orchestrators do not matter; the
    creations of one user are serialised (the user's pairing lock) like the user's pairings."""
    store.lock_user(connection, user)
    # the workgroup exists: the caller checked `wg:write` on it
    private = cast(tuple[bool], connection.execute(_PRIVATE, {"user": user, "wg": wg_id}).fetchone())
    if not private[0]:
        raise HubError(orchestrator.UNAVAILABLE, detail={"reason": "not_private"})


def _free(connection: Connection, user: UUID) -> int:
    """The smallest number that no open hosted orchestrator of the user holds."""
    taken = {number for (number,) in connection.execute(_OPEN_NUMBERS, (user,)).fetchall()}
    return next(candidate for candidate in range(1, len(taken) + 2) if candidate not in taken)


def mark(connection: Connection, user: UUID, task_id: UUID, now: datetime) -> None:
    """Record `task_id` as one more hosted orchestrator of the user (after `check_new`, in the creating transaction,
    under the user's lock) with the smallest number that no open one of the user holds. A row the previous hub code
    wrote during the rollout is taken over first, with its own number; then the table of 0053 names the new one, the
    user's newest, for that code."""
    rollout = connection.execute(_ROLLOUT, (user,)).fetchone()
    if rollout is not None:
        connection.execute(_INSERT, (rollout[0], user, rollout[1], _free(connection, user)))
    connection.execute(_INSERT, (task_id, user, now, _free(connection, user)))
    connection.execute(
        "INSERT INTO hub.hosted_orchestrator (user_id, task_id, created_at) VALUES (%s, %s, %s)"
        " ON CONFLICT (user_id) DO UPDATE SET task_id = EXCLUDED.task_id, created_at = EXCLUDED.created_at",
        (user, task_id, now),
    )


def newest_main(connection: Connection, user: UUID) -> tuple[UUID, UUID | None] | None:
    """`(session, device)` of the newest main session of the user's newest hosted orchestrator whose task is not closed
    (the first row of `view`, which `GET /v1/me/orchestrator` names as `orchestrator`; the device None before the
    session has one), None without such a hosted orchestrator or without a main session. The Telegram channel runs in
    that session (its status, `agent_hub.telegram`)."""
    row = connection.execute(_view_sql(), (user, 1)).fetchone()
    return None if row is None or row[8] is None else (cast(UUID, row[8]), cast(UUID | None, row[10]))


def newest_main_device(connection: Connection, user: UUID) -> UUID | None:
    """The device of `newest_main`, None without one: the Telegram channel runs there (also the link request
    `telegram.link`, `agent_hub.requests.store`)."""
    found = newest_main(connection, user)
    return None if found is None else found[1]


def is_hosted_task(connection: Connection, task_id: UUID) -> bool:
    """Whether the task is a hosted orchestrator of its owner."""
    row = connection.execute(f"SELECT 1 FROM {ROWS} h WHERE h.task_id = %s", (task_id,)).fetchone()
    return row is not None


def is_hosted_session(connection: Connection, session_id: UUID) -> bool:
    """Whether the session is a main session of a hosted orchestrator's task."""
    row = connection.execute(
        f"SELECT 1 FROM hub.session s JOIN {ROWS} h ON h.task_id = s.task_id WHERE s.id = %s AND s.depth = 0",
        (session_id,),
    ).fetchone()
    return row is not None


def locked(connection: Connection, task_id: UUID, name: str | None) -> None:
    """`403 forbidden` (reason `orchestrator`) for a change of the task's profile to `name`: the built-in
    `orchestrator` comes only with the creation of a hosted orchestrator (`tasks.service._profile_snapshot`), never
    by a change, and a task with that snapshot never changes it. So the snapshot means "created as a hosted
    orchestrator"; the task's own snapshot decides, as for its agent's limit in `keys.resolve_agent`. A task without
    a row has no snapshot: only `name` decides."""
    row = connection.execute("SELECT agent_profile->>'name' FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    if ORCHESTRATOR in (None if row is None else row[0], name):
        raise HubError("forbidden", detail={"reason": "orchestrator"})


def skip_gesture(connection: Connection, user: UUID, pairing_id: UUID) -> bool:
    """Whether the confirmation of `pairing_id` by the user's browser session needs no pairing-tagged login: an open
    pairing of a main session of one of the user's own hosted orchestrators (module docstring)."""
    row = connection.execute(
        "SELECT 1 FROM hub.agent a JOIN hub.session s ON s.id = a.session_id"
        f" JOIN {ROWS} h ON h.task_id = s.task_id"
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


def _entry(row: tuple[Any, ...], now: datetime, waiting: frozenset[str]) -> dict[str, Any]:
    """One hosted orchestrator of `view` (a row of `_view_sql`) with its computed `status`; `waiting`: the main
    sessions a prompt waits for undelivered."""
    (task_id, org_id, wg_id, task_state, created_at, number, task_reason, task_since) = row[:8]
    (session_id, session_state, device_id, session_reason, wait_until, session_since, interrupted) = row[8:15]
    agent_id, agent_state, expires_at, last_used_at = row[15:]
    agent = None if agent_id is None else store.public_state(agent_state, expires_at, now)
    facts = Facts(task_state, task_reason, task_since)
    if session_id is not None:
        facts = Facts(
            task_state,
            task_reason,
            task_since,
            session_state=session_state,
            session_reason=session_reason,
            session_since=session_since,
            wait_until=wait_until,
            agent_state=agent,
            interrupted=bool(interrupted),
            prompt_waiting=str(session_id) in waiting,
        )
    return {
        "task_id": str(task_id),
        "number": number,
        "org_id": str(org_id),
        "wg_id": str(wg_id),
        "task_state": task_state,
        "created_at": format_time(created_at),
        "session": None
        if session_id is None
        else {
            "session_id": str(session_id),
            "state": session_state,
            "device_id": None if device_id is None else str(device_id),
        },
        "agent": None
        if agent_id is None
        else {
            "agent_id": str(agent_id),
            "state": agent,
            "last_used_at": None if last_used_at is None else format_time(last_used_at),
        },
        "status": status(facts, now).as_json(),
    }


def _waiting(connection: Connection, task_ids: list[UUID]) -> frozenset[str]:
    """The main sessions of the tasks a prompt waits for undelivered (`sessions.prompts.holders`)."""
    if not task_ids:
        return frozenset()
    # the prompt routing imports the session transitions, which import this module
    from agent_hub.sessions import prompts  # noqa: PLC0415

    held = prompts.holders(prompts.routing(connection, task_ids))
    return frozenset(item.session_id for _prompt, item in held.values())


def view(connection: Connection, user: UUID, now: datetime) -> dict[str, Any]:
    """`GET /v1/me/orchestrator`: `orchestrators`, the user's hosted orchestrators whose task is not closed, newest
    first (at most `LISTED`, `truncated: true` when there are more), each with its number, its task, the task's newest
    main session, that session's newest orchestrator agent (`state` as the agent list shows it, `last_used_at`) and
    the computed `status`; `orchestrator` the first of them or null."""
    rows = connection.execute(_view_sql(), (user, LISTED + 1)).fetchall()
    if any(row[5] is None for row in rows):
        # a row of the rollout (`hosted_rows`): the number it gets at the user's next creation
        rows = [row if row[5] is not None else (*row[:5], _free(connection, user), *row[6:]) for row in rows]
    listed = rows[:LISTED]
    waiting = _waiting(connection, [row[0] for row in listed])
    found = [_entry(row, now, waiting) for row in listed]
    cut = {"truncated": True} if len(rows) > LISTED else {}
    return {"orchestrator": found[0] if found else None, "orchestrators": found, **cut}
