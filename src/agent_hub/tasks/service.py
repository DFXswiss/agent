"""Writing tasks: creation, follow-up prompts and closing (03-api.md sections 4.6, 4.6.1, 4.6.3; ADR-002).

**`create_task`** (`POST /v1/tasks`, `wg:write`): the body is `{task_id, wg_id, events:[task.meta, prompt]}`; both
events must be wg-scope events of that workgroup that name the task (`400 request_invalid` with the pointer
otherwise). One transaction (03-api.md section 4.6.1 step 3): the events through `append_events`, the task
(`scheduling`, first `task_transition`), the main session (`requested`, depth 0, `claude-code`), the scheduler's
decision (device and `estimate_ms` and the task `starting`, or the task stays `scheduling` with a waiting reason of
03-api.md section 4.6.2), the audit row `task.create`. The task is always created (ADR-075 section 7): a workgroup
without any active assigned device waits with `no_device` or `platform_access_required`. An optional `placement`
(else the workgroup default) is checked and stored with the task (`agent_hub.placement.service`: `403
placement_forbidden`, `409 placement_invalid`). The main session is triggered by the creating user (`triggered_by`,
ADR-083 section 2). Creating a task notifies nobody: the creator sees the waiting reason with the task (a workgroup
without devices may receive many tasks at once); `prompt.waiting_for_device` is only sent for follow-ups and when a
device goes offline.
After the commit: the event announcement, the hint `session.start`, the `task`/`session` frames and `task.state`.
Idempotency over `task_id`: the same request again (same workgroup, owner, GitHub identity, byte-identical events and,
when the request names one, the same stored `placement`; without one the stored workgroup default is not compared)
answers the current state of the task with `replayed: true`; anything else under a known `task_id` is
`409 id_conflict`. An optional `github_identity` (ADR-078 section 3) must be usable by the caller for a task of the
workgroup - an own record, or a company record of the workgroup's organization enabled for the workgroup and never in a
private organization (ADR-113; `403 identity_forbidden`, `agent_hub.github.identities`) - and passes the feature gate
of the org (`409 peer_outdated`); it is stored as `task.github_identity`.

**`add_prompt`** (`POST /v1/tasks/{task}/prompts`, `task:write`): the `prompt` event (of the task, in its workgroup) is
stored, then the task is locked. Follow-ups of one task are serialised before anything else (a per-task advisory lock,
then the hub time, always later than the newest main session), so of two concurrent follow-ups on an ended session both
reach the new main session (A-09). The prompt goes to the main session: a live session gets the hint `prompt
{session_id, scope_id, scope_seq}` from its device (idle: delivered; suspended: resumed first; still starting or
working: queued by the runner); after `stopping`/`stopped`/`failed` (or on a closed task, which is reopened) the hub
creates a new main session placed by the scheduler on any suitable device (triggered by the prompt's author). The hint
carries `via_agent: true` when the user's agent sent the prompt (ADR-083 section 1). A prompt that waits for a device
(the main session has none and waits with a reason of the category `waiting_for_device`, or its device is offline)
notifies its author once (`prompt.waiting_for_device`). That session continues the **same conversation**: the device
state names the previous main session (`resume_from`) and the task's newest context checkpoint (`context`), which the
runner restores before it resumes the agent (03-api.md section 4.6.3, ADR-072); only when no checkpoint can be used does
the session start a new conversation, and the runner reports that. Replays answer the original `scope_seq` and session.

**`close_task`** (`POST /v1/tasks/{task}/close`, `task:write`): the task becomes `closed` (audit `task.close`), every
live session `stopping` (the device gets `session.control {action:"stop"}`), a session that never got a device
`stopped`. Closing a closed task answers it unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.agents import hosted
from agent_hub.analysis import request as analysis_request
from agent_hub.attention import store as attention_store
from agent_hub.audit.chain import ACTING_AGENT
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.keys import Principal
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.events import notify
from agent_hub.events.store import StoredEvent, append_events, hub_error, stored_event
from agent_hub.github import identities
from agent_hub.http.context import HubContext
from agent_hub.log.events import check_replay
from agent_hub.modes.choice import choose
from agent_hub.notifications import rules
from agent_hub.orgs import rights
from agent_hub.placement import service as placement
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.scheduler import load
from agent_hub.scheduler.core import CATEGORIES, WAITING_FOR_DEVICE, Decision, NoPlacement
from agent_hub.sessions import localinput as local_sessions
from agent_hub.sessions import prompts, recovery, rows
from agent_hub.sessions.derive import ENDING, FINAL, IDLE, SCHEDULING, STOPPED, STOPPING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import create_main_session
from agent_hub.sessions.taskstate import Actor, TaskRow, audit, close_task, lock_task, refresh_task
from agent_hub.sessions.transitions import SessionRow, hub_transition, lock_session
from agent_hub.stream import presence
from agent_hub.tasks import fields

Connection = psycopg.Connection[Any]
KINDS = ("task.meta", "prompt")
CONTROL_HINT = "session.control"
PROMPT_HINT = "prompt"
# The first key of the two-key advisory lock (its key space never meets the one-key locks such as the audit lock);
# the second is a hash of the task ID (a collision only serialises two tasks' follow-ups).
PROMPT_LOCK = 742180201
TICK = timedelta(microseconds=1)


@dataclass
class Outcome:
    """The answer of a write and what to announce after its commit."""

    body: dict[str, Any]
    stored: list[StoredEvent] = field(default_factory=list)
    effects: Effects = field(default_factory=Effects)

    def announce(self) -> None:
        """Send the event announcement and the effects (after the commit)."""
        notify.announce(self.stored)
        self.effects.flush()


def check_event(event: object, index: str, kind: str, task_id: UUID, wg_id: UUID) -> None:
    """A task event names the task and lies in the workgroup scope (`request_invalid` with the pointer otherwise)."""
    header = event.get("header") if isinstance(event, dict) else None
    if not isinstance(header, dict):
        raise HubError("request_invalid", detail={"pointers": [f"{index}/header"]})
    expected = {"kind": kind, "task": str(task_id), "scope": "wg", "scope_id": str(wg_id)}
    for name, value in expected.items():
        if header.get(name) != value:
            raise HubError("request_invalid", detail={"pointers": [f"{index}/header/{name}"]})


def new_session_id(now: datetime) -> UUID:
    """A UUIDv7 for a session the hub creates, at the hub clock."""
    return UUID(uuid7(int(now.timestamp() * 1000)))


def _session_answer(connection: Connection, session_id: str) -> dict[str, Any]:
    session = cast(dict[str, Any], rows.session_json(connection, session_id))
    return {key: session[key] for key in ("session_id", "state", "device_id", "estimate_ms")}


def _first_main(connection: Connection, task_id: UUID) -> str | None:
    """The task's first main session; None for a captured task that has not started (ADR-107)."""
    row = connection.execute(
        "SELECT id FROM hub.session WHERE task_id = %s AND depth = 0 ORDER BY created_at, id LIMIT 1", (task_id,)
    ).fetchone()
    return None if row is None else str(row[0])


@dataclass(frozen=True)
class Ticket:
    """The ticket fields a `POST /v1/tasks` names (ADR-107 section 5): the stored defaults when omitted."""

    urgency: str = "normal"
    assignee_id: UUID | None = None
    topic_id: UUID | None = None

    def stored(self) -> tuple[str, UUID | None, UUID | None]:
        return (self.urgency, self.assignee_id, self.topic_id)


@dataclass(frozen=True)
class Given:
    """What a `POST /v1/tasks` chose besides its events: a repeat must choose the same (module docstring)."""

    github_identity: UUID | None
    requested: tuple[UUID, str | None] | None
    analysis: dict[str, Any] | None = None
    """The analysis fields the request named (scope, and `since`/`until` when given; ADR-097 section 1): a repetition
    names the same values (an omitted time is not compared, its default moves with the hub's time)."""
    ticket: Ticket = field(default_factory=Ticket)
    orchestrator: bool = False
    """The request named `orchestrator: true` (ADR-320): a repetition names it too."""
    local_session: bool = False
    """A local session on the caller's own Mac (ADR-308): a repetition names it as well."""
    imported: bool = False
    """A captured task from a bulk import (ADR-455 section 7): a repetition names the same value."""


def _first_local(connection: Connection, task_id: UUID) -> bool:
    """The task's first main session is local (ADR-308)."""
    row = connection.execute(
        "SELECT 1 FROM hub.session WHERE task_id = %s AND depth = 0 AND local_session LIMIT 1", (task_id,)
    ).fetchone()
    return row is not None


def _was_imported(connection: Connection, task_id: UUID) -> bool:
    """The task was created by a bulk import: its audit row `task.create` says `imported` (ADR-455 section 7)."""
    found = connection.execute(
        "SELECT 1 FROM hub.audit WHERE task_id = %s AND action = 'task.create' AND detail ? 'imported' LIMIT 1",
        (task_id,),
    ).fetchone()
    return found is not None


def _replayed_create(
    connection: Connection,
    user: UUID,
    task_id: UUID,
    wg_id: UUID,
    events: Sequence[dict[str, Any]],
    *,
    given: Given,
) -> dict[str, Any]:
    """The answer to a repeated `POST /v1/tasks` (module docstring), `409 id_conflict` for other content."""
    unchanged()
    found = connection.execute(
        "SELECT wg_id, owner_id, github_identity, placement_device_id, placement_vm_id, analysis, urgency,"
        " assignee_id, topic_id FROM hub.task WHERE id = %s",
        (task_id,),
    ).fetchone()
    if found is None or (found[0], found[1], found[2]) != (wg_id, user, given.github_identity):
        raise HubError("id_conflict")
    if tuple(found[6:9]) != given.ticket.stored():
        raise HubError("id_conflict")
    if (found[5] is None) != (given.analysis is None) or any(
        found[5].get(name) != value for name, value in (given.analysis or {}).items()
    ):
        raise HubError("id_conflict")
    local = _first_local(connection, task_id)
    if local != given.local_session:
        raise HubError("id_conflict")
    if not local and given.requested is not None and (found[3], found[4]) != given.requested:
        raise HubError("id_conflict")
    if hosted.is_hosted_task(connection, task_id) != given.orchestrator:
        raise HubError("id_conflict")
    if _was_imported(connection, task_id) != given.imported:
        raise HubError("id_conflict")
    results = []
    for event in events:
        stored = stored_event(connection, str(event["header"]["id"]))
        if stored is None or stored[0]["header"].get("task") != str(task_id):
            raise HubError("id_conflict")
        try:
            check_replay(stored[0], event)
        except CryptoError as error:
            raise hub_error(error) from None
        results.append({"id": event["header"]["id"], "scope_id": stored[1], "scope_seq": stored[2], "replayed": True})
    first = _first_main(connection, task_id)
    return {
        "task": rows.task_json(connection, task_id),
        "session": None if first is None else _session_answer(connection, first),
        "events": results,
        "replayed": True,
    }


def _choose_modes(
    context: HubContext,
    connection: Connection,
    *,
    principal: Principal | None,
    user: UUID,
    task: TaskRow,
    modes: Sequence[str],
    effects: Effects,
) -> None:
    """The working modes chosen with a new task: only what the person names, nothing by default (ADR-098 section 2);
    a captured task keeps them for its first start (ADR-107)."""
    if modes:
        choose(
            context,
            connection,
            principal=cast(Principal, principal),
            user=user,
            task=task,
            names=modes,
            effects=effects,
        )


@dataclass(frozen=True)
class NewTask:
    """What decides the profile snapshot of a new task (`_profile_snapshot`)."""

    user: UUID
    task_id: UUID
    wg_id: UUID
    now: datetime
    captured: bool


def _profile_snapshot(
    connection: Connection, new: NewTask, checked: analysis_request.Analysis | None, *, orchestrator: bool
) -> Jsonb | None:
    """The task's profile snapshot at its creation: an analysis's (ADR-097); for the user's hosted orchestrator
    (ADR-320) the built-in `orchestrator`, after its checks (never captured or an analysis, `400 request_invalid`; only
    in the user's private organization and one per user, `hosted.check_new`) and with its row (`hosted.mark`, checked
    against the task at the commit); else none."""
    if orchestrator:
        if new.captured or checked is not None:
            raise HubError("request_invalid", detail={"pointers": ["/orchestrator"]})
        hosted.check_new(connection, new.user, new.wg_id)
        hosted.mark(connection, new.user, new.task_id, new.now)
        return Jsonb(BUILTIN[ORCHESTRATOR].as_json())
    return None if checked is None else Jsonb(checked.profile().as_json())


def _check_local(
    local: bool,
    events: Sequence[Any],
    requested: tuple[UUID, str | None] | None,
    analysis: object,
    *,
    orchestrator: bool,
) -> None:
    """A local task (ADR-308, second revision) names only its `task.meta` and no placement - it runs on its starter's
    own computer, which is no device -, and is no analysis and never the user's hosted orchestrator (ADR-320), which
    runs on a VM."""
    if local and orchestrator:
        raise HubError("request_invalid", detail={"pointers": ["/orchestrator"]})
    if local and (len(events) != 1 or requested is not None or analysis is not None):
        raise HubError("request_invalid", detail={"pointers": ["/local"]})


def _create_detail(
    checked: analysis_request.Analysis | None,
    ticket: Ticket,
    *,
    captured: bool,
    local: bool,
    orchestrator: bool,
    imported: bool,
) -> dict[str, Any]:
    """The detail of the audit `task.create`: the origin, the user's hosted orchestrator (ADR-320), an analysis's
    scope, a captured (ADR-107), imported (ADR-455) or local task (ADR-308), and the initial ticket fields."""
    detail: dict[str, Any] = {"origin": "browser", **({"orchestrator": True} if orchestrator else {})}
    if checked is not None:
        detail["analysis"] = checked.scope
    if captured:
        detail["captured"] = True
    detail.update({"imported": True} if imported else {})
    detail.update({"local": True} if local else {})
    return {**detail, **fields.initial(*ticket.stored())}


def _placed(
    context: HubContext,
    connection: Connection,
    *,
    user: UUID,
    wg_id: UUID,
    requested: tuple[UUID, str | None] | None,
    now: datetime,
    local: bool,
    captured: bool,
) -> tuple[Any, Decision | None]:
    """The stored placement of a new task and the decision for its main session: a local session runs on its
    starter's own computer, no device, and stores no placement (ADR-308, second revision: `local_sessions.LOCAL`,
    which places nothing); a captured task has none (ADR-107)."""
    if local:
        return None, local_sessions.LOCAL
    pin = placement.for_new_task(connection, wg_id, requested)
    if captured:
        return pin, None
    return pin, load.decide(connection, wg_id, now, context.config.device_online_seconds, pin=pin, owner=user)


def create_task(
    context: HubContext,
    user: UUID,
    task_id: UUID,
    wg_id: UUID,
    events: Sequence[dict[str, Any]],
    *,
    requested: tuple[UUID, str | None] | None = None,
    github_identity: UUID | None = None,
    author: str | None = None,
    analysis: Mapping[str, Any] | None = None,
    modes: Sequence[str] = (),
    principal: Principal | None = None,
    ticket: Ticket | None = None,
    orchestrator: bool = False,
    local: bool = False,
    imported: bool = False,
) -> Outcome:
    """`POST /v1/tasks` (module docstring); `requested` is the chosen device and VM of the request, `author` the
    author of the events (the user's own-identity agent, ADR-082; default the user), `analysis` the request's
    analysis (ADR-097), `modes` the working modes the creating person chooses and `principal` the request's principal
    (ADR-098 section 3, `agent_hub.modes.choice`), `ticket` its ticket fields (ADR-107), `orchestrator` the user's
    hosted orchestrator (ADR-320: only in the user's private organization, one per user, with the built-in profile
    `orchestrator`; never captured, an analysis or local). `events` holds the `task.meta` and the `prompt`, or only the
    `task.meta` of a captured task: no session, no scheduler decision, state `idle`, status `todo`. `local` (ADR-308,
    second revision): only the `task.meta` and no placement; the main session is local, on no device, and waits for
    its starter's agent to report it (`POST /v1/sessions/{session}/local`, `agent_hub.sessions.localinput`).
    `imported` (ADR-455 section 7): a captured task from a bulk import, recorded in its audit row
    (`400 request_invalid` with the pointer `/imported` for any other task)."""
    now = context.clock()
    fields_given = ticket or Ticket()
    given = Given(
        github_identity=github_identity,
        requested=requested,
        analysis=None if analysis is None else dict(analysis),
        ticket=fields_given,
        orchestrator=orchestrator,
        local_session=local,
        imported=imported,
    )
    actor = Actor("user", user)
    _check_local(local, events, requested, analysis, orchestrator=orchestrator)
    captured = len(events) == 1 and not local
    if captured and analysis is not None:
        raise HubError("request_invalid", detail={"pointers": ["/analysis"]})
    if imported and not captured:
        raise HubError("request_invalid", detail={"pointers": ["/imported"]})
    with context.pool.connection() as connection, connection.transaction():
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg_id, write=True)
        for position, (event, kind) in enumerate(zip(events, KINDS[: len(events)], strict=True)):
            check_event(event, f"/events/{position}", kind, task_id, wg_id)
        known = connection.execute("SELECT 1 FROM hub.task WHERE id = %s", (task_id,)).fetchone()
        if known is not None:
            return Outcome(body=_replayed_create(connection, user, task_id, wg_id, events, given=given))
        # checked against the hub's time only for a new task: a late retry still gets the stored answer
        checked = None if analysis is None else analysis_request.parse(analysis, now)
        if github_identity is not None:
            identities.require_choice(
                connection, github_identity, user, wg_id=wg_id, root_key=context.config.platform_root_key
            )
        if checked is not None:
            analysis_request.require_features(
                connection, cast(UUID, rights.wg_org(connection, wg_id)), context.config.platform_root_key
            )
        org_id = cast(UUID, rights.wg_org(connection, wg_id))
        fields.check_assignee(connection, org_id, fields_given.assignee_id, "/assignee_id")
        fields.check_topic(connection, org_id, fields_given.topic_id, "/topic_id")
        pin, decision = _placed(
            context, connection, user=user, wg_id=wg_id, requested=requested, now=now, local=local, captured=captured
        )
        stored = append_events(
            connection, list(events), author or str(user), now=now, root_key=context.config.platform_root_key
        )
        if any(item.replayed for item in stored):
            if not all(item.replayed for item in stored):
                raise HubError("id_conflict")
            return Outcome(body=_replayed_create(connection, user, task_id, wg_id, events, given=given))
        state = IDLE if captured else SCHEDULING
        inserted = connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at,"
            " github_identity, analysis, agent_profile, status, urgency, assignee_id, topic_id)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO NOTHING RETURNING id",
            (
                task_id,
                org_id,
                wg_id,
                user,
                state,
                now,
                now,
                now,
                github_identity,
                None if checked is None else Jsonb(checked.stored()),
                _profile_snapshot(
                    connection, NewTask(user, task_id, wg_id, now, captured), checked, orchestrator=orchestrator
                ),
                fields.TODO if captured else fields.IN_PROGRESS,
                *fields_given.stored(),
            ),
        ).fetchone()
        if inserted is None:  # a concurrent create of the same task_id with other events committed first
            raise HubError("id_conflict")
        connection.execute(
            "INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id) VALUES (%s, 1, %s, NULL, %s, %s)",
            (task_id, state, now, user),
        )
        placement.store_for_new_task(connection, task_id, pin)
        task = TaskRow(task_id, org_id, wg_id, user, state, None)
        detail = _create_detail(
            checked, fields_given, captured=captured, local=local, orchestrator=orchestrator, imported=imported
        )
        audit(connection, actor, "task.create", task, now, detail=detail)
        outcome = Outcome(body={}, stored=stored)
        _choose_modes(
            context, connection, principal=principal, user=user, task=task, modes=modes, effects=outcome.effects
        )
        if decision is None:
            # a captured task's attention record: `done/idle`, no agent works on it (ADR-107 section 6, ADR-108)
            attention_store.refresh(connection, task_id, now, outcome.effects)
            outcome.effects.org_frame(org_id, "task", rows.task_json(connection, task_id) or {})
            outcome.body = {
                "task": rows.task_json(connection, task_id),
                "session": None,
                "events": [item.result() for item in stored],
            }
            return outcome
        session_id = new_session_id(now)
        create_main_session(
            connection,
            task,
            session_id,
            decision,
            now,
            actor=actor,
            effects=outcome.effects,
            triggered_by=user,
            local=local,
        )
        outcome.body = {
            "task": rows.task_json(connection, task_id),
            "session": _session_answer(connection, str(session_id)),
            "events": [item.result() for item in stored],
        }
    return outcome


def waits_for_device(decision: Decision) -> bool:
    """The new main session waits for a device: no placement, with a reason of the category `waiting_for_device`
    (`agent_hub.scheduler.core.CATEGORIES`, the situation view of KOR-39)."""
    return isinstance(decision, NoPlacement) and CATEGORIES.get(decision.reason) == WAITING_FOR_DEVICE


def notify_waiting(connection: Connection, event_id: str, now: datetime, effects: Effects) -> None:
    """`prompt.waiting_for_device` for a prompt routed to a session without an online device; the `notification`
    frame after the commit."""
    for notification in rules.waiting_rule(connection, [event_id], now):
        effects.user_frame(notification.recipient_id, "notification", notification.to_json())


def _main(connection: Connection, task_id: UUID) -> SessionRow | None:
    row = connection.execute(
        "SELECT id, task_id, device_id, state FROM hub.session WHERE task_id = %s AND depth = 0"
        " ORDER BY created_at DESC, id DESC LIMIT 1 FOR UPDATE",
        (task_id,),
    ).fetchone()
    return None if row is None else SessionRow(*row)


def task_for_write(connection: Connection, user: UUID, task_id: UUID) -> TaskRow:
    """The task if the user may write it (`404 not_found` unknown, `403 forbidden` without `task:write`)."""
    found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    if found is None:
        raise HubError("not_found")
    rights.require(connection, user, rights.TASK_WRITE, wg_id=found[0], write=True)
    return cast(TaskRow, lock_task(connection, task_id))


def _prompt_time(connection: Connection, context: HubContext, task_id: UUID) -> datetime:
    """Serialise the follow-up prompts of one task and give the receipt time (A-09).

    A transaction-level advisory lock per task is taken before any other lock (only `add_prompt` takes it, so it
    cannot invert the lock order of the tasks area), and the hub time is read only after it, always later than the
    newest main session (by one tick of PostgreSQL's microsecond resolution at least, so the order of the sessions
    never depends on their IDs). A prompt is thus never received before a main session that a concurrent follow-up
    created first, and it belongs to the session it was routed to (`agent_hub.sessions.prompts`). The one main session
    created outside this lock - by `prompts.carry_over` when the device ends a session (it holds the task lock, which
    is taken after this one, so it cannot take this lock without inverting the order) - can be created after this
    time was read; the prompt then belongs to the ended session and is carried over to that new one, so it is still
    delivered once and in order (only a replay of the request answers the ended session's ID)."""
    connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, str(task_id)))
    newest = cast(
        tuple[datetime | None],
        connection.execute(
            "SELECT max(created_at) FROM hub.session WHERE task_id = %s AND depth = 0", (task_id,)
        ).fetchone(),
    )[0]
    # a captured task has no main session before its first prompt (ADR-107)
    return context.clock() if newest is None else max(context.clock(), newest + TICK)


def add_prompt(
    context: HubContext, user: UUID, task_id: UUID, event: dict[str, Any], *, author: str | None = None
) -> Outcome:
    """`POST /v1/tasks/{task}/prompts` (module docstring; `author` as for `create_task`)."""
    actor = Actor("user", user)
    with context.pool.connection() as connection, connection.transaction():
        found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
        if found is None:
            raise HubError("not_found")
        # a support person with a `write` release prompts in an existing task (ADR-096 section 4)
        rights.require(connection, user, rights.TASK_WRITE, wg_id=found[0], write=True, support_write=True)
        check_event(event, "/event", "prompt", task_id, found[0])
        if local_sessions.live_local(connection, task_id):
            # a local session takes keys, not prompts (ADR-308 section 6)
            raise HubError("session_local")
        now = _prompt_time(connection, context, task_id)
        stored = append_events(
            connection, [event], author or str(user), now=now, root_key=context.config.platform_root_key
        )
        item = stored[0]
        received = cast(
            tuple[datetime],
            connection.execute("SELECT received_at FROM hub.event WHERE id = %s", (item.id,)).fetchone(),
        )[0]
        if item.replayed:
            session_id = prompts.session_of(connection, task_id, received)
            unchanged()
            return Outcome(body={"scope_seq": item.scope_seq, "session_id": session_id, "replayed": True})
        task = cast(TaskRow, lock_task(connection, task_id))
        outcome = Outcome(body={}, stored=stored)
        main = _main(connection, task_id)
        window = context.config.device_online_seconds
        if main is None or main.state in ENDING or task.state == "closed":
            # an agent starts (a captured task's first, or a new one after the last ended): todo becomes inProgress, and
            # a closed task reopens (completed becomes inProgress through the trigger `task_status`); either change is
            # a row `task.fields` of the task's history (ADR-455 section 1)
            reopen = task.state == "closed"
            if fields.start_progress(connection, task.id) or reopen:
                audit(connection, actor, "task.fields", task, now, detail={"status": fields.IN_PROGRESS})
            decision = load.decide(
                connection,
                task.wg_id,
                now,
                window,
                pin=load.task_pin(connection, task.id),
                owner=task.owner_id,
            )
            new_id = new_session_id(now)
            create_main_session(
                connection,
                task,
                new_id,
                decision,
                now,
                actor=actor,
                effects=outcome.effects,
                reopen=reopen,
                triggered_by=user,
            )
            session_id = str(new_id)
            waiting = waits_for_device(decision)
        else:
            session_id = str(main.id)
            if main.device_id is None:  # it waits with the task's scheduling reason
                waiting = CATEGORIES.get(task.state_reason or "") == WAITING_FOR_DEVICE
                # a person wrote: the platform's automatic attempt waits no longer for its time (HOT-51)
                recovery.hurry(connection, main.id)
            else:
                waiting = not presence.is_online(connection, main.device_id, now, window)
            if main.device_id is not None:
                hint: dict[str, Any] = {
                    "session_id": session_id,
                    "scope_id": item.scope_id,
                    "scope_seq": item.scope_seq,
                }
                if ACTING_AGENT.get() is not None:
                    hint["via_agent"] = True
                outcome.effects.hint(main.device_id, PROMPT_HINT, hint)
            refresh_task(connection, task, now, actor, outcome.effects)
        if waiting:
            notify_waiting(connection, item.id, now, outcome.effects)
        outcome.body = {"scope_seq": item.scope_seq, "session_id": session_id}
    return outcome


def stop_sessions(connection: Connection, task: TaskRow, now: datetime, actor: Actor, effects: Effects) -> None:
    """Every live session of a locked task: `stopping` with a stop hint, or `stopped` without a device; a local session
    keeps the `stop` for its starter's agent, which ends Claude Code on the person's computer (ADR-308 second revision,
    `agent_hub.sessions.localinput.report`)."""
    found = connection.execute(
        "SELECT id, task_id, device_id, state, local_session FROM hub.session WHERE task_id = %s ORDER BY id"
        " FOR UPDATE",
        (task.id,),
    ).fetchall()
    for row in found:
        session = SessionRow(*row[:4])
        if session.state in FINAL:
            continue
        if row[4]:
            local_sessions.keep_control(connection, session.id, "stop")
        if session.device_id is None:
            hub_transition(connection, task, session, STOPPED, now, actor=actor, effects=effects)
        elif hub_transition(connection, task, session, STOPPING, now, actor=actor, effects=effects):
            effects.hint(session.device_id, CONTROL_HINT, {"session_id": str(session.id), "action": "stop"})


def close(context: HubContext, user: UUID, task_id: UUID) -> Outcome:
    """`POST /v1/tasks/{task}/close` (module docstring)."""
    now = context.clock()
    actor = Actor("user", user)
    with context.pool.connection() as connection, connection.transaction():
        task = task_for_write(connection, user, task_id)
        outcome = Outcome(body={})
        if task.state != "closed":
            closed = close_task(connection, task, now, actor, outcome.effects)
            stop_sessions(connection, closed, now, actor, outcome.effects)
            audit(connection, actor, "task.close", closed, now, detail={"by": "user"})
            outcome.effects.org_frame(closed.org_id, "task", rows.task_json(connection, task_id) or {})
        else:
            unchanged()  # closing a closed task again
        outcome.body = {"task": rows.task_json(connection, task_id)}
    return outcome


def control(context: HubContext, user: UUID, session_id: UUID, action: str) -> Outcome:
    """`POST /v1/sessions/{session}/control` (`task:write`): the hint `session.control {session_id, action}` to the
    session's device and the audit row `session.control`. A session that already ended is left alone; a local session
    keeps the action for its starter's agent, which gets it with its next heartbeat (ADR-308, second revision); any
    other session without a device has no runner to ask: `stop` ends it at once (`stopped`), `interrupt` does
    nothing."""
    now = context.clock()
    actor = Actor("user", user)
    with context.pool.connection() as connection, connection.transaction():
        found = connection.execute("SELECT task_id FROM hub.session WHERE id = %s", (session_id,)).fetchone()
        if found is None:
            raise HubError("not_found")
        task = task_for_write(connection, user, found[0])
        session = cast(SessionRow, lock_session(connection, session_id))
        outcome = Outcome(body={})
        if session.state not in FINAL:
            if session.device_id is not None:
                outcome.effects.hint(session.device_id, CONTROL_HINT, {"session_id": str(session_id), "action": action})
            elif local_sessions.keep_control(connection, session_id, action):
                pass  # a local session: its starter's agent gets it with the next heartbeat (ADR-308)
            elif action == "stop":
                hub_transition(connection, task, session, STOPPED, now, actor=actor, effects=outcome.effects)
        audit(
            connection,
            actor,
            "session.control",
            task,
            now,
            detail={"action": action},
            session_id=session.id,
            device_id=session.device_id,
            target=("session", session.id),
        )
    return outcome
