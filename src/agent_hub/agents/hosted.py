"""The user's hosted orchestrator (ADR-320, ADR-763; 11-agent-access.md section 11a).

A hosted orchestrator is a task of the user in the user's private organization whose main session is one of the user's
orchestrators on a platform device (ADR-082 sections 6 and 9.6). It is the same session orchestrator as the one a user
makes by hand; what is new here:

- **Exactly one per user, always the same one** (ADR-763, the owner's decision of 2026-12-07; the rows in
  `hub.hosted_orchestrator_task`, read together with the table of 0053 through `hosted_rows.ROWS`): `POST /v1/tasks`
  with `orchestrator: true` creates the user's hosted orchestrator only while the user has none (`check_new` under the
  user's lock, which `lock_new` takes before the creation's events and audit lock, `mark` in the same transaction); a
  second one is `409 orchestrator_unavailable` with reason `exists`, whatever the state of the first one's task, also
  under concurrent requests (the lock serialises the creations of one user; the unique index on `user_id` of migration
  0097_hosted_orchestrator_one_per_user holds it in the database as well, and `mark` answers a row it meets with the
  same refusal). A repetition of the creating request answers it again (`replayed`). The user's other orchestrators
  (local agents, ADR-432) are not touched. The table of 0053 (`hub.hosted_orchestrator`, one row per user) keeps naming
  it for the hub code of the previous release during a rollout.
  Only in the user's private organization (private, founded by the user, the user its only active user
  member; else `409 orchestrator_unavailable` with reason `not_private`), never together with an analysis or as a
  captured task (`400 request_invalid` `/orchestrator`). Closing it is closing its task: its session ends, its agent is
  revoked (`session_ended`); the task stays the user's hosted orchestrator, and the next prompt reopens it with a new
  main session (`status` `closed` is `resumable`). `hub.hosted_orchestrator_task` holds at most one row per user (no
  user had more when measured on 2026-12-08, ADR-763 section 2a); a user can still have two through a row only
  the table of 0053 names (`hosted_rows`), and `view` then names one of them (`THE_ONE_ORDER`).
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
  user's credential key. Stopped and failed still revoke. After a move to another VM the session's device reports the
  claim `missing` until the hub-ordered restore is reported claimed (`orchestrator.report_claim`); meanwhile `status`
  says `connecting`, not `running`.
- **`view`** (`GET /v1/me/orchestrator`): `orchestrator`, the user's hosted orchestrator (`THE_ONE_ORDER`, also when its
  task is closed), with its task, its newest main session, that session's newest orchestrator agent and its
  **`status`** (ADR-320 section 1a): the phase the hub computes from these rows - the page and the agent tool show it
  as it is and derive nothing themselves, so a suspended session is never shown as starting (2026-12-04: the page said
  "Orchestrator wird gestartet" for two days while the session was paused for model quota). `orchestrators` names it
  once more while its task is not closed, for the web client of ADR-432 section 7 during a rollout.
- **`channel`** and **`newest_main_device`**: the Telegram channel runs in the newest main session of the user's
  hosted orchestrator - the row of `view` (`orchestrator`) - that has a device, on that device (`agent_hub.telegram`,
  the device request `telegram.link`); **`newest_main`** is that row's newest main session, with a device or not yet.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import orchestrator, store
from agent_hub.agents.hosted_rows import ROWS
from agent_hub.crypto.encoding import format_time
from agent_hub.db import kept
from agent_hub.db.arrays import uuid_array
from agent_hub.errors import HubError
from agent_hub.profiles.model import ORCHESTRATOR
from agent_hub.sessions.derive import DEVICE_FAILED, INTERRUPTED_SQL, MODEL_STOP_REASONS

Connection = psycopg.Connection[Any]

EXISTS = "exists"
"""The reason of `409 orchestrator_unavailable` for a second hosted orchestrator of a user (ADR-763)."""

_PRIVATE = (
    "SELECT o.private AND o.created_by = %(user)s AND NOT EXISTS (SELECT 1 FROM hub.org_member m"
    " WHERE m.org_id = o.id AND m.kind = 'user' AND m.removed_seq IS NULL AND m.principal_id <> %(user)s)"
    " FROM hub.org o JOIN hub.wg w ON w.org_id = o.id WHERE w.id = %(wg)s"
)

_ANY = f"SELECT 1 FROM {ROWS} h WHERE h.user_id = %s LIMIT 1"

THE_ONE_ORDER = "(t.state <> 'closed') DESC, h.created_at DESC, h.task_id DESC"
"""Which hosted orchestrator of a user is the one `view` names: the newest whose task is not closed, else the newest.
`hub.hosted_orchestrator_task` holds at most one row per user (unique index of 0097_hosted_orchestrator_one_per_user),
so the order decides only for a user whose second one is a row only the table of 0053 names (`hosted_rows`; ADR-763
section 4: nothing is closed or deleted automatically)."""


_HOSTED = f" FROM {ROWS} h JOIN hub.task t ON t.id = h.task_id"
"""The user's hosted orchestrators with their tasks (`h`, `t`), the rows `view` and `newest_main` choose from."""
_NEWEST_MAIN = (
    " FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1"
)
"""The newest main session of the task `t` (the end of a lateral subquery whose select list the caller names)."""
_THE_ONE = f" WHERE h.user_id = %s ORDER BY {THE_ONE_ORDER} LIMIT 1"
"""The one hosted orchestrator of the user `view` names."""
_NEWEST_MAIN_SQL = (
    f"SELECT s.id, s.device_id{_HOSTED} LEFT JOIN LATERAL (SELECT s.id, s.device_id{_NEWEST_MAIN}) s ON true{_THE_ONE}"
)
"""`newest_main`: the session and device of the row of `view` (`_view_sql`), built from the same parts, without the
columns only `status` judges."""
_CHANNEL_SQL = (
    f"SELECT s.id, s.device_id{_HOSTED} LEFT JOIN LATERAL (SELECT s.id, s.device_id FROM hub.session s"
    " WHERE s.task_id = t.id AND s.depth = 0 AND s.device_id IS NOT NULL ORDER BY s.created_at DESC, s.id DESC LIMIT 1)"
    f" s ON true{_THE_ONE}"
)
"""`channel`: as `_NEWEST_MAIN_SQL`, of the main sessions that have a device."""


def _view_sql() -> str:
    """The row of `view`: the user's hosted orchestrator (`THE_ONE_ORDER`) with its task, the task's newest main session
    (with what `status` judges) and that session's newest orchestrator agent."""
    # the watchdog's "since" imports the session transitions, which import this module
    from agent_hub.failover.watchdog import SINCE_SQL  # noqa: PLC0415

    return (
        "SELECT t.id, t.org_id, t.wg_id, t.state, h.created_at, h.number, t.state_reason, t.state_at,"
        " s.id, s.state, s.device_id, s.state_reason, s.wait_until, s.since, s.interrupted,"
        " a.id, a.state, a.expires_at, a.last_used_at, a.vm_claim, a.vm_claim_missing_since"
        f"{_HOSTED}"
        " LEFT JOIN LATERAL (SELECT s.id, s.state, s.device_id, s.state_reason, s.wait_until,"
        f" COALESCE({SINCE_SQL}, s.created_at) AS since, {INTERRUPTED_SQL} AS interrupted{_NEWEST_MAIN}) s ON true"
        " LEFT JOIN LATERAL (SELECT id, state, expires_at, last_used_at, vm_claim, vm_claim_missing_since"
        " FROM hub.agent"
        " WHERE session_id = s.id AND user_id = h.user_id ORDER BY created_at DESC, id DESC LIMIT 1) a ON true"
        f"{_THE_ONE}"
    )


def in_private_org(connection: Connection, user: UUID | str, wg_id: UUID | str) -> bool:
    """The workgroup belongs to the user's private organization: a private one the user created, with no other user as
    an active member (`_PRIVATE`; also ADR-904 decision 13, `agent_hub.vault.store.owner_only`); False for an unknown
    workgroup."""
    row = connection.execute(_PRIVATE, {"user": user, "wg": wg_id}).fetchone()
    return row is not None and bool(row[0])


def lock_new(connection: Connection, user: UUID) -> None:
    """The user's lock (the pairing lock, `store.lock_user`, held to the commit) for the creation of the user's hosted
    orchestrator, taken before every other lock of the creating transaction: before `append_events` and so before the
    global audit lock, the place of that lock in the one lock order (`store.lock_user`). Taken after the audit lock, a
    creation waited for it while an orchestrator registration of the same user (`orchestrator.register`) held it and
    waited for the audit lock."""
    store.lock_user(connection, user)


def check_new(connection: Connection, user: UUID, wg_id: UUID) -> None:
    """The user's hosted orchestrator may be created in the workgroup `wg_id` (module docstring): `409
    orchestrator_unavailable` with reason `not_private` outside the user's private organization, with reason `exists`
    while the user has one already (whatever the state of its task; also a row only the previous hub code wrote). The
    creations of one user are serialised by the user's lock, which the caller took first (`lock_new`), so of two
    concurrent creations the second one sees the first one's row and is refused."""
    # the workgroup exists: the caller checked `wg:write` on it
    if not in_private_org(connection, user, wg_id):
        raise HubError(orchestrator.UNAVAILABLE, detail={"reason": "not_private"})
    if connection.execute(_ANY, (user,)).fetchone() is not None:
        raise HubError(orchestrator.UNAVAILABLE, detail={"reason": EXISTS})


def mark(connection: Connection, user: UUID, task_id: UUID, now: datetime) -> None:
    """Record `task_id` as the user's hosted orchestrator (after `check_new`, in the creating transaction, under the
    user's lock; its number is 1, the default name "Orchestrator"); the table of 0053 names it for the previous hub
    code. The unique index of `0097_hosted_orchestrator_one_per_user` holds one row per user in the database itself: a
    row of the user that is there already, whichever path wrote it, is `409 orchestrator_unavailable` with reason
    `exists`, as in `check_new`, and nothing is written."""
    stored = connection.execute(
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, 1)"
        " ON CONFLICT (user_id) DO NOTHING RETURNING task_id",
        (task_id, user, now),
    ).fetchone()
    if stored is None:
        raise HubError(orchestrator.UNAVAILABLE, detail={"reason": EXISTS})
    connection.execute(
        "INSERT INTO hub.hosted_orchestrator (user_id, task_id, created_at) VALUES (%s, %s, %s)"
        " ON CONFLICT (user_id) DO UPDATE SET task_id = EXCLUDED.task_id, created_at = EXCLUDED.created_at",
        (user, task_id, now),
    )


def newest_main(connection: Connection, user: UUID) -> tuple[UUID, UUID | None] | None:
    """`(session, device)` of the newest main session of the user's hosted orchestrator (the row of `view`, which
    `GET /v1/me/orchestrator` names as `orchestrator`, `THE_ONE_ORDER`; the device None before the session has one),
    None without a hosted orchestrator or without a main session. It reads only the session and its device
    (`_NEWEST_MAIN_SQL`, the same parts as `_view_sql`)."""
    row = connection.execute(_NEWEST_MAIN_SQL, (user,)).fetchone()
    if row is None:
        return None
    session_id, device = row
    return None if session_id is None else (cast(UUID, session_id), cast(UUID | None, device))


def channel(connection: Connection, user: UUID) -> tuple[UUID, UUID] | None:
    """`(session, device)` the user's Telegram channel runs in (`agent_hub.telegram`, asked by every status report of a
    device): the newest main session of the user's hosted orchestrator that has a device, None without one. While a new
    main session waits for its device, or fails before it gets one, the device of the one before keeps the bot: it tells
    the chat that its messages are kept (ADR-706 section 4), where with no device serving nobody would answer and
    Telegram drops them after 24 hours. The new session's device takes the channel over as soon as it has one."""
    row = connection.execute(_CHANNEL_SQL, (user,)).fetchone()
    return None if row is None or row[0] is None else (cast(UUID, row[0]), cast(UUID, row[1]))


_CONNECTED = (
    "SELECT state = 'active' AND vm_claim IS DISTINCT FROM %s FROM hub.agent WHERE session_id = %s AND user_id = %s"
    " ORDER BY created_at DESC, id DESC LIMIT 1"
)
"""`connected`: the session's newest orchestrator agent of the user (as in `_view_sql`; index `agent_session`)."""


def connected(connection: Connection, session_id: UUID, user: UUID) -> bool:
    """Whether the session serves the user's orchestrator tools: its newest orchestrator agent of the user is `active`
    and its claim is not measured `missing` in the session's VM - `status` `running`, not `connecting`. A main session
    the platform placed without a prompt (the monitor sweep, `agent_hub.monitorops.orchestrator`) has no agent until
    the owner's browser approves one (ADR-320 section 2): it runs without the agent tool, so it cannot read another
    task's answer (`agent_hub.monitorops.notices.listed` holds the notices that need it)."""
    row = connection.execute(_CONNECTED, (orchestrator.MISSING, session_id, user)).fetchone()
    return row is not None and bool(row[0])


def newest_main_device(connection: Connection, user: UUID) -> UUID | None:
    """The device of `channel`, None without one: the Telegram channel runs there (also the link request
    `telegram.link`, `agent_hub.requests.store`)."""
    found = channel(connection, user)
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


def parks(connection: Connection, session_id: UUID, state: str, task_state: str) -> bool:
    """Whether the end of the session into `state` parks its orchestrator for the next main session of its task
    (`orchestrator.end_session(park=True)`, step 7 of `agent_hub.agents.orchestrator`; the owner's decision of
    2026-12-22): a hosted orchestrator's main session that ended by itself - `stopped` or `failed`, not stopped by a
    person (`failover.held`) and not with its task closed."""
    if state not in ENDED or task_state == "closed" or not is_hosted_session(connection, session_id):
        return False
    from agent_hub.sessions import failover  # noqa: PLC0415 - the session modules import this one

    return not failover.held(connection, session_id)[0]


def keeps_on_suspend(connection: Connection, session_id: UUID) -> bool:
    """Whether a suspend of the session keeps its orchestrator (a hosted orchestrator's main session)."""
    return is_hosted_session(connection, session_id)


PROMPT_HOLD_SECONDS = 180
"""How long a device keeps the prompts of a hosted orchestrator's main session back while the session's present VM does
not serve its claimed orchestrator (`prompt_gate`, ADR-320 section 4). A restore after a move takes about 31 s (measured
on 2026-12-26: the device's measurement every 30 s, its report, the hub's order and the import), so the bound leaves
room for several further rounds of it, and it stays below the 300 s after which the hub's watchdog ends a session that
takes no prompt (`failover.watchdog.PROMPT_SECONDS`). Afterwards the device hands the prompts over with a sentence that
names the missing tools; the restore itself goes on (`orchestrator.RESTORE_BOUND_SECONDS`)."""


def prompt_gate(state: str | None, claim: str | None, missing_since: datetime | None) -> dict[str, Any] | None:
    """The hub's rule for the prompts of a hosted orchestrator's main session (`orchestrator_gate` of the device state,
    ADR-320 section 4) from the session's newest orchestrator agent: `hold_s`, the seconds the device holds them while
    the session's present VM serves no confirmed claim, and `since`, the hub's time of the first `missing` report (null
    before one). An active agent: `PROMPT_HOLD_SECONDS`, whatever claim the hub stores - right after a move that is
    still `claimed` from the former VM, so only the device's own measurement in the present VM lets a prompt pass. An
    agent revoked because its claim is `lost`: 0, no restore comes any more, so the prompts go on with the sentence.
    None without an agent, before its first claim (a first pairing) and for one revoked for another reason: no rule."""
    if state == "active":
        hold = PROMPT_HOLD_SECONDS
    elif state == "revoked" and claim == orchestrator.LOST:
        hold = 0
    else:
        return None
    return {"hold_s": hold, "since": None if missing_since is None else format_time(missing_since)}


def kept_on_suspend(connection: Connection, session_ids: Sequence[UUID | str]) -> dict[str, dict[str, Any] | None]:
    """`keeps_on_suspend` of several sessions in one read: the IDs (as text) of those whose suspend keeps their
    orchestrator, each with its `prompt_gate` (`GET /v1/device/state`, ADR-1191)."""
    rows = kept.rows(connection, kept_on_suspend_read(session_ids))
    return {str(row[0]): prompt_gate(row[1], row[2], row[3]) for row in rows}


def kept_on_suspend_read(session_ids: Sequence[UUID | str]) -> kept.Read:
    """The read of `kept_on_suspend`."""
    return kept.Read(
        "SELECT s.id::text, a.state, a.vm_claim, a.vm_claim_missing_since"
        f" FROM hub.session s JOIN {ROWS} h ON h.task_id = s.task_id"
        " LEFT JOIN LATERAL (SELECT state, vm_claim, vm_claim_missing_since FROM hub.agent"
        " WHERE session_id = s.id AND user_id = h.user_id ORDER BY created_at DESC, id DESC LIMIT 1) a ON true"
        " WHERE s.id = ANY(%s::uuid[]) AND s.depth = 0",
        (uuid_array(session_ids),),
    )


STARTING = frozenset(
    {"requested", "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering", "resuming"}
)
"""The states of a main session on its way to run (the start chain and a resume)."""
ENDED = frozenset({"stopped", "failed"})
CREDIT = frozenset({"credit_exhausted", "budget_exceeded"})
"""Pause reasons only new credit ends: a prompt would wait as well (`billing.pause`), so no resume is offered."""
QUOTA = "model_quota_exhausted"
CLAIM_MISSING = "claim_missing"
"""The `reason` of `connecting` while the agent is active and its claim is missing in the session's VM (ADR-320 section
4): the hub restores it, so the page waits and does not pair anew. `since` is then the time of the first report."""
CLAIM_LOST = "claim_lost"
"""The `reason` of `connecting` after the hub revoked the agent because its claim could not be restored (`vm_claim`
`lost`): the session runs without its tools, and the page pairs it anew."""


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
    claim_missing: bool = False
    """The session's device measured the agent's claim missing in the session's VM (`vm_claim` `missing`, ADR-320
    section 4): the agent is active at the hub, but the VM does not serve its tools until the state is restored."""
    claim_lost: bool = False
    """The claim could not be restored (`vm_claim` `lost`): the agent is revoked and the session pairs anew."""
    missing_since: datetime | None = None
    """When the claim was first reported missing in the session's VM (`vm_claim_missing_since`)."""


def status(facts: Facts, now: datetime) -> Status:
    """The state of the hosted orchestrator (module docstring, ADR-320 section 1a), computed here and never in a client:

    - `closed`: its task is closed; it stays the user's hosted orchestrator, and a prompt reopens its task and starts
      a new main session (ADR-763), so it is `resumable`;
    - `ended`: no main session, or it `stopped`/`failed` (`reason`: its failure reason); a prompt starts a new one;
    - `stopping`: the session is being stopped; nothing to do until it ended;
    - `waiting`: the session's device failed (`reason` `device_failed`); the platform continues it by itself;
    - `starting`: a session on its way (`step`: the session state; `reason`: the task's waiting reason while it is
      scheduled, e.g. `capacity_exhausted`);
    - `paused`: the session is suspended (`reason`: the pause reason, null for an idle suspend; `until`: when a quota
      pause ends by itself);
    - `connecting`: the session runs and its agent is not active yet (the page approves it in the background), or it is
      active and the session's device measured its claim missing in the session's VM (`reason` `claim_missing`: after a
      move to another VM, until the hub-ordered restore is reported claimed; the page waits instead of pairing), or
      that claim could not be restored (`reason` `claim_lost`: the page pairs anew) - `since` is for both the time the
      claim was first reported missing;
    - `running`: the session runs, its agent is active and claimed in the session's VM (or no measurement says
      otherwise).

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
        return Status("closed", facts.task_since, resumable=True)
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
        # the row of a paused session keeps the stop of a turn the model provider refused (ADR-4581,
        # `agent_hub.sessions.transitions`): that is no reason of the pause
        reason = None if facts.session_reason in MODEL_STOP_REASONS else facts.session_reason
        until = facts.wait_until if reason == QUOTA else None
        ahead = until is not None and until > now
        resumable = reason not in CREDIT and not ahead and not waiting
        return Status("paused", since, reason=reason, until=until, resumable=resumable, prompt_waiting=waiting)
    if facts.agent_state == "active" and facts.claim_missing:
        # the agent is connected, its VM serves it again once the hub-ordered restore is claimed: no new pairing
        return Status("connecting", facts.missing_since or since, reason=CLAIM_MISSING, prompt_waiting=waiting)
    if facts.agent_state != "active" and facts.claim_lost:
        return Status("connecting", facts.missing_since or since, reason=CLAIM_LOST, prompt_waiting=waiting)
    return Status("running" if facts.agent_state == "active" else "connecting", since, prompt_waiting=waiting)


def _entry(row: tuple[Any, ...], now: datetime, waiting: frozenset[str]) -> dict[str, Any]:
    """One hosted orchestrator of `view` (a row of `_view_sql`) with its computed `status`; `waiting`: the main
    sessions a prompt waits for undelivered."""
    (task_id, org_id, wg_id, task_state, created_at, number, task_reason, task_since) = row[:8]
    (session_id, session_state, device_id, session_reason, wait_until, session_since, interrupted) = row[8:15]
    agent_id, agent_state, expires_at, last_used_at, vm_claim, missing_since = row[15:]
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
            claim_missing=vm_claim == orchestrator.MISSING,
            claim_lost=vm_claim == orchestrator.LOST,
            missing_since=missing_since,
        )
    return {
        "task_id": str(task_id),
        "number": 1 if number is None else number,  # a row of the rollout (`hosted_rows`) has none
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


def _waiting(connection: Connection, task_id: UUID) -> frozenset[str]:
    """The main sessions of the task a prompt waits for undelivered (`sessions.prompts.holders`)."""
    # the prompt routing imports the session transitions, which import this module
    from agent_hub.sessions import prompts  # noqa: PLC0415

    held = prompts.holders(prompts.routing(connection, [task_id]))
    return frozenset(item.session_id for _prompt, item in held.values())


def view(connection: Connection, user: UUID, now: datetime) -> dict[str, Any]:
    """`GET /v1/me/orchestrator`: `orchestrator`, the user's hosted orchestrator (`THE_ONE_ORDER`, also when its task is
    closed) with its number, its task, the task's newest main session, that session's newest orchestrator agent
    (`state` as the agent list shows it, `last_used_at`) and the computed `status`, or null while the user has none;
    `orchestrators` the same entry while its task is not closed, else empty (the member the web client of ADR-432
    section 7 reads during a rollout)."""
    row = connection.execute(_view_sql(), (user,)).fetchone()
    if row is None:
        return {"orchestrator": None, "orchestrators": []}
    found = _entry(row, now, _waiting(connection, row[0]))
    return {"orchestrator": found, "orchestrators": [] if found["task_state"] == "closed" else [found]}
