"""Writing tasks: creation, follow-up prompts and closing (03-api.md sections 4.6, 4.6.1, 4.6.3; ADR-002).

**`create_task`** (`POST /v1/tasks`, `wg:write`): the body is `{task_id, wg_id, events:[task.meta, prompt]}`; both
events must be wg-scope events of that workgroup that name the task (`400 request_invalid` with the pointer
otherwise). One transaction (03-api.md section 4.6.1 step 3): the events through `append_events`, the task
(`scheduling`, first `task_transition`), the main session (`requested`, depth 0, `claude-code`) waiting without a
device and without a reason (`scheduler.core.AFTER_ANSWER`, the situation view's `queued`), the audit row
`task.create`, and the internal signal `sessions.waiting` of its workgroup. The request decides no placement (ADR-2431
decision 9 as amended, ADR-1191): right after the answer the scheduler's worker places the session by the rule of every
waiting session (`agent_hub.scheduler.reschedule`: device and `estimate_ms`, the hint `session.start` and the task
`starting`, or the task stays `scheduling` with a waiting reason of 03-api.md section 4.6.2), and the job
`scheduler.reschedule` does so within 15 s when the hub process ended before its worker ran. The answer names the
session as waiting; the placement follows as `session` and `task` frames. The task is always created (ADR-075 section
7): a workgroup without any active assigned device waits with `no_device` or `platform_access_required`, which the
worker sets. An optional `placement`
(only from a platform operator, a preference, rule E-78; `"automatic"` and none: the scheduler chooses) is checked
and stored with the task (`agent_hub.placement.service`: `403 placement_forbidden`, `409 placement_invalid`). The
main session is triggered by the creating user (`triggered_by`, ADR-083 section 2). Creating a task notifies nobody:
the creator sees the waiting reason with the task (a workgroup without devices may receive many tasks at once);
`prompt.waiting_for_device` is only sent for follow-ups and when a device goes offline.
After the commit: the event announcement, the `task`/`session` frames, `task.state` and `sessions.waiting`.
Idempotency over `task_id`: the same request again (same workgroup, owner, GitHub identity, byte-identical events and,
when the request names one, the same stored `placement` - none for `"automatic"`; without one the stored choice
is not compared)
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
creates a new main session (triggered by the prompt's author), waiting without a device like the main session of a new
task: the scheduler's worker places it on any suitable device right after the answer (ADR-2431 decision 9 as amended;
the placement after a move's release of ADR-631 section 4 stays in the request, below). The hint
carries `via_agent: true` when the user's agent sent the prompt (ADR-083 section 1). A prompt that waits for a device
(the main session has none and waits with a reason of the category `waiting_for_device`, or its device is offline)
notifies its author once (`prompt.waiting_for_device`) - for a new main session the worker does it when it leaves the
session waiting with such a reason (`agent_hub.scheduler.reschedule`); so does a prompt to a started main session on a
device below the minimum runner version, which gets no hint (KONZEPT E-89: its device state withholds the prompt, and
the failover sweep continues the session on another device, `agent_hub.failover.outdated`). That session continues the
**same
conversation**: the device state names the previous main session (`resume_from`) and the task's newest context
checkpoint (`context`), which the runner restores before it resumes the agent (03-api.md section 4.6.3, ADR-072);
only when no checkpoint can be used does the session start a new conversation, and the runner reports that. Replays
answer the original `scope_seq` and session.
**A task that moves** (ADR-631 sections 3 and 4, `agent_hub.capacity`; no gate since ADR-1284): the
room of a task whose main session waits (`idle`, `suspended`) on a short device is computed before `append_events`
(`rebalance.prepare`), and after `lock_task` the prompt asks the device to release the session (`rebalance.on_prompt`,
which re-reads only the bookings). While a main session is released - its mark is open, or it is
`stopping` with `device_short` and no person asked to stop it (`session.control` `stop`) - a
prompt is stored and routed to it as always,
but the hub sends no hint and creates no session: the session's end creates the next one, which takes it. After a
person's stop the end creates no next session, so a prompt creates the next main session at once.
With `running_only` (ADR-706: the agent tool sends it with every prompt whose sealed body names a `channel`, a text
the user sent over Telegram) the prompt never starts a main session and never reopens the task: when the task has no
main session, its main session is `stopping`, `stopped` or `failed`, or the task is closed, nothing is stored and the
answer is `409 orchestrator_unavailable` with reason `not_running`, decided under the same locks as the start. The hub
cannot read the sealed body; the flag only narrows what the sender's own write may do, so it needs no right. This holds
also for a main session that is `stopping` for a move (`device_short`): the prompt is refused and not held, so the end
of that session starts no main session for it. A prompt with `running_only` to a main session that still waits
(`idle`, `suspended`) while its mark is open and the gate is on is held like any other: the move continues the running
task, so it starts no session of its own.

**`close_task`** (`POST /v1/tasks/{task}/close`, `task:write`): the task becomes `closed` (audit `task.close`), every
live session `stopping` (the device gets `session.control {action:"stop"}`), a session that never got a device
`stopped`. Closing a closed task answers it unchanged. With `unprompted: true` (the sandbox of a person's tool,
`agent-platform browser close`, ADR-5285) it is closed only for its owner and only while it holds no prompt, else `409
conflict` `owner` or `started` and nothing changes; decided under the lock every prompt of the task takes first
(`_prompt_time`), so a prompt that arrives at the same time either keeps the task open or comes after its end and
reopens it as always.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.agents import combinations, defaults, hosted, orchestrator, pinning
from agent_hub.agents.combinations import Combination
from agent_hub.agents.keys import key_id_of
from agent_hub.agents.store import full_access
from agent_hub.analysis import request as analysis_request
from agent_hub.attention import store as attention_store
from agent_hub.audit.chain import ACTING_AGENT, AuditRow
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.keys import Principal
from agent_hub.capacity import rebalance, room
from agent_hub.config import ModelCatalog
from agent_hub.costs.attribution import first_meta
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import is_uuid7, uuid7
from agent_hub.device import runner_version
from agent_hub.errors import HubError
from agent_hub.events import notify
from agent_hub.events.store import StoredEvent, append_events, hub_error, stored_event
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT, TASK_TODOS, Switches
from agent_hub.github import identities
from agent_hub.handling import settings as handling_settings
from agent_hub.handling import task as handling_task
from agent_hub.http.context import HubContext
from agent_hub.log.events import check_replay
from agent_hub.models.allowed import check as check_catalog_model
from agent_hub.models.allowed import check_task as check_model
from agent_hub.modes.choice import choose
from agent_hub.monitorops import notices as monitor_notices
from agent_hub.notifications import rules
from agent_hub.orgs import rights
from agent_hub.placement import service as placement
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.records import store as todo_store
from agent_hub.release import canary, review_page
from agent_hub.scheduler.core import (
    AFTER_ANSWER,
    CATEGORIES,
    DEVICE_OFFLINE,
    WAITING_FOR_DEVICE,
    Decision,
    NoPlacement,
    after_answer,
)
from agent_hub.sessions import compaction, compaction_kept, prompts, rechoice, recovery, rows
from agent_hub.sessions.derive import ENDING, FINAL, IDLE, SCHEDULING, STOPPED, STOPPING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import create_main_session
from agent_hub.sessions.taskstate import Actor, TaskRow, audit, close_task, lock_task, refresh_task
from agent_hub.sessions.transitions import SessionRow, Step, allowed, hub_transition, lock_session, record_all
from agent_hub.stream import presence
from agent_hub.tasks import fields
from agent_hub.watchers import changes as watched

Connection = psycopg.Connection[Any]
KINDS = ("task.meta", "prompt")
TODO_KIND = "task.todo"
"""The kind of the sealed text of each to-do of origin `order` a creation carries (`todos`, switch `task_todos`)."""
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
    notices: list[rules.Notification] = field(default_factory=list)
    """The notification rows the write stored, published by the route after the commit with their recipients' unread
    counts (`agent_hub.notifications.rules.publish_rows`)."""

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


def event_id(event: dict[str, Any], pointer: str) -> UUID:
    """The header ID of an event whose header `check_event` checked: a UUIDv7 (`400 request_invalid` at
    `<pointer>/header/id` otherwise), read before any lookup of the event."""
    found = event["header"].get("id")
    if not is_uuid7(found):
        raise HubError("request_invalid", detail={"pointers": [f"{pointer}/header/id"]})
    return UUID(found)


def order_todo_ids(todos: Sequence[dict[str, Any]], task_id: UUID, wg_id: UUID) -> list[tuple[UUID, UUID]]:
    """The to-dos of origin `order` a creation carries (`todos`, switch `task_todos`), each as the pair of the to-do's
    ID and the ID of its text's event: each item is the sealed `task.todo` of the task in its workgroup scope
    (`check_event`) with a UUIDv7 as its header `id` (`event_id`), and its header `ref` is the to-do's ID, a UUIDv7
    named once in the list (`400 request_invalid` at `/todos/<i>/header/ref` otherwise). Only the clear header is
    read; the text stays sealed."""
    found: list[tuple[UUID, UUID]] = []
    for position, event in enumerate(todos):
        pointer = f"/todos/{position}"
        check_event(event, pointer, TODO_KIND, task_id, wg_id)
        text_event = event_id(event, pointer)
        ref = event["header"].get("ref")
        if not is_uuid7(ref) or any(UUID(ref) == todo for todo, _ in found):
            raise HubError("request_invalid", detail={"pointers": [f"{pointer}/header/ref"]})
        found.append((UUID(ref), text_event))
    return found


def _one_run(results: Sequence[dict[str, Any]]) -> bool:
    """The events of a repeated creation are the ones its one `append_events` stored: one workgroup scope and
    consecutive positions in the order of the request (that call holds the scope's head until its commit, so its
    events take consecutive positions). With the text events bound by `text_event_id`, a prompt or `task.meta`
    stored later for the task cannot take the place of the creation's own."""
    first = results[0]
    return all(
        item["scope_id"] == first["scope_id"] and item["scope_seq"] == first["scope_seq"] + offset
        for offset, item in enumerate(results)
    )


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
    requested: placement.Requested
    analysis: dict[str, Any] | None = None
    """The analysis fields the request named (scope, and `since`/`until` when given; ADR-097 section 1): a repetition
    names the same values (an omitted time is not compared, its default moves with the hub's time)."""
    ticket: Ticket = field(default_factory=Ticket)
    orchestrator: bool = False
    """The request named `orchestrator: true` (ADR-320): a repetition names it too."""
    start: bool = False
    """The request named `start: true` (KONZEPT E-56): the task it repeats has its main session."""
    model_id: str | None = None
    """The task's model the request named (KONZEPT E-65, ADR-641 section 1): a repetition names the same."""
    imported: bool = False
    """A captured task from a bulk import (ADR-455 section 7): a repetition names the same value."""
    handling: str | None = None
    """The handling the request named (ADR-1012 section 1): a repetition that names one names the stored one."""
    combination: pinning.Requested = pinning.NONE
    """The combination fields the request named (ADR-1027): a repetition names the same combination; one that names
    none repeats a task whose model came from its workgroup's default as well."""
    early_compaction: bool | None = None
    """The choice of the earlier compaction the request named (ADR-5798): a repetition names the stored one, and one
    that names none repeats a task with the default, on."""
    release_request: str | None = None
    """The release request whose canary the task is (ADR-1821 section 13): a repetition names the same."""
    release_review: review_page.Asked | None = None
    """The review of a release the task is (`agent_hub.release.review_page`): a repetition names the same."""


def _same_combination(
    connection: Connection, task_id: UUID, wg_id: UUID, given: Given, stored_model: str | None
) -> bool:
    """A repeated `POST /v1/tasks` names what the task holds: the same combination when it names one, and the same
    model - for a pinned task that names neither a combination nor a model, the model the first request took from its
    workgroup's default (ADR-1027), whatever that default says now. A task stored before the hub kept where its model
    came from is compared with the default of now."""
    pinned = pinning.of_task(connection, task_id)
    if given.combination.names_combination:
        named = tuple(given.combination.values.get(name) for name in combinations.FIELDS)
        if pinned is None or (pinned.program, pinned.family, pinned.kind) != named:
            return False
    if stored_model == given.model_id:
        return True
    if given.model_id is not None or pinned is None or given.combination.names_combination:
        return False
    if pinned.defaulted is not None:
        return pinned.defaulted
    return stored_model == defaults.of(connection, wg_id)[1]


IMPORTED_QUERY = "SELECT 1 FROM hub.audit WHERE task_id = %s AND action = 'task.create' AND detail ? 'imported' LIMIT 1"
"""Served by the index `audit_task (task_id, seq DESC)`: only the audit rows of the one task are read."""


def _was_imported(connection: Connection, task_id: UUID) -> bool:
    """The task was created by a bulk import: its audit row `task.create` says `imported` (ADR-455 section 7)."""
    found = connection.execute(IMPORTED_QUERY, (task_id,)).fetchone()
    return found is not None


def _replayed_create(
    connection: Connection,
    user: UUID,
    task_id: UUID,
    wg_id: UUID,
    events: Sequence[dict[str, Any]],
    *,
    given: Given,
    todos: Sequence[dict[str, Any]] = (),
    todo_ids: Sequence[tuple[UUID, UUID]] | None = None,
) -> dict[str, Any]:
    """The answer to a repeated `POST /v1/tasks` (module docstring), `409 id_conflict` for other content. `todos` are
    the sealed texts of the to-dos of origin `order` the request carries and `todo_ids` their pairs of to-do ID and
    text event ID (`order_todo_ids`), None while the switch `task_todos` is off: while it is on the repetition names
    exactly the task's to-dos of origin `order` with the events the creation stored as their texts, in their order
    (`records.store.order_todos`, none for a task created without them), and its events and texts are the ones the
    creation stored in its one `append_events`, one run of consecutive positions of the workgroup scope in the order
    of the request (`_one_run`); anything else is `409 id_conflict` before an event is read, and nothing is written."""
    unchanged()
    found = connection.execute(
        "SELECT wg_id, owner_id, github_identity, placement_device_id, placement_vm_id, analysis, urgency,"
        " assignee_id, topic_id, model_id, handling, model_by_role, early_compaction FROM hub.task"
        " WHERE id = %s",
        (task_id,),
    ).fetchone()
    if found is None or (found[0], found[1], found[2]) != (wg_id, user, given.github_identity):
        raise HubError("id_conflict")
    # a request without a model matches the role model the hub stored for it as no model, whatever the
    # organization's setting says now (ADR-1012 section 4); the rest is the rule of the combination (ADR-1027)
    stored_model = None if given.model_id is None and found[11] else found[9]
    if not _same_combination(connection, task_id, wg_id, given, stored_model) or given.handling not in (
        None,
        found[10],
    ):
        raise HubError("id_conflict")
    if tuple(found[6:9]) != given.ticket.stored() or found[12] != (given.early_compaction is not False):
        raise HubError("id_conflict")
    if (found[5] is None) != (given.analysis is None) or any(
        found[5].get(name) != value for name, value in (given.analysis or {}).items()
    ):
        raise HubError("id_conflict")
    chosen = (None, None) if isinstance(given.requested, str) else given.requested
    if chosen is not None and (found[3], found[4]) != chosen:
        raise HubError("id_conflict")
    if (
        hosted.is_hosted_task(connection, task_id) != given.orchestrator
        or canary.request_of(connection, task_id) != given.release_request
        or review_page.asked_of(connection, task_id) != given.release_review
    ):
        raise HubError("id_conflict")
    if _was_imported(connection, task_id) != given.imported or (
        todo_ids is not None and todo_store.order_todos(connection, task_id) != list(todo_ids)
    ):
        raise HubError("id_conflict")
    results = []
    for event in [*events, *todos]:
        stored = stored_event(connection, str(event["header"]["id"]))
        if stored is None or stored[0]["header"].get("task") != str(task_id):
            raise HubError("id_conflict")
        try:
            check_replay(stored[0], event)
        except CryptoError as error:
            raise hub_error(error) from None
        results.append({"id": event["header"]["id"], "scope_id": stored[1], "scope_seq": stored[2], "replayed": True})
    if todos and not _one_run(results):
        raise HubError("id_conflict")
    first = _first_main(connection, task_id)
    if given.start and first is None:
        raise HubError("id_conflict")  # a captured task repeated with `start`: its answer would name no session
    return {
        "task": rows.task_json(connection, task_id),
        "session": None if first is None else _session_answer(connection, first),
        "events": results[: len(events)],
        **({"todos": results[len(events) :]} if todos else {}),
        "replayed": True,
    }


def _start_review_and_modes(
    context: HubContext,
    connection: Connection,
    asked: review_page.Asked | None,
    *,
    principal: Principal | None,
    user: UUID,
    task: TaskRow,
    modes: Sequence[str],
    now: datetime,
    effects: Effects,
    starts: bool,
) -> None:
    """The review of a release the new task is (`review_page.start`, nothing for every other task), and the working
    modes chosen with it, which a review never has (`_check_review`): only what the person names, nothing by default
    (ADR-098 section 2); a captured task keeps them for its first start (ADR-107). Last, for a task that starts no
    session now, what applies to it of the earlier compaction (ADR-5798); the others get that with their session."""
    review_page.start(
        connection,
        asked,
        user=user,
        org=task.org_id,
        wg=task.wg_id,
        task=task.id,
        now=now,
        switches=context.config.features,
        effects=effects,
    )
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
    if not starts:
        compaction_kept.keep(connection, [task.id])


@dataclass(frozen=True)
class NewTask:
    """What decides the profile snapshot of a new task (`_profile_snapshot`)."""

    user: UUID
    task_id: UUID
    wg_id: UUID
    now: datetime
    captured: bool


def _lock_hosted(connection: Connection, user: UUID, *, orchestrator: bool) -> None:
    """The creation of the user's hosted orchestrator takes the user's pairing lock before every lock of
    `append_events` and before the global audit lock (`hosted.lock_new`); any other task takes none."""
    if orchestrator:
        hosted.lock_new(connection, user)


def _profile_snapshot(
    connection: Connection, new: NewTask, checked: analysis_request.Analysis | None, *, orchestrator: bool
) -> Jsonb | None:
    """The task's profile snapshot at its creation: an analysis's (ADR-097); for a hosted orchestrator of the user
    (ADR-320) the built-in `orchestrator`, after its checks (never captured or an analysis, `400 request_invalid`; only
    in the user's private organization, exactly one per user, `hosted.check_new`) and with its row (`hosted.mark`,
    checked against the task at the commit); else none."""
    if orchestrator:
        if new.captured or checked is not None:
            raise HubError("request_invalid", detail={"pointers": ["/orchestrator"]})
        hosted.check_new(connection, new.user, new.wg_id)
        hosted.mark(connection, new.user, new.task_id, new.now)
        return Jsonb(BUILTIN[ORCHESTRATOR].as_json())
    return None if checked is None else Jsonb(checked.profile().as_json())


def _create_detail(
    checked: analysis_request.Analysis | None,
    ticket: Ticket,
    *,
    captured: bool,
    orchestrator: bool,
    imported: bool,
    handling: str | None = None,
    early_compaction: bool | None = None,
    todos: int = 0,
) -> dict[str, Any]:
    """The detail of the audit `task.create`: the origin, the user's hosted orchestrator (ADR-320), an analysis's
    scope, a captured (ADR-107) or imported task (ADR-455), the handling the person chose (ADR-1012 section 1), the
    choice of the earlier compaction the person named (ADR-5798), the count of to-dos of origin `order` the creation
    wrote (switch `task_todos`; absent without one) and the initial ticket fields."""
    detail: dict[str, Any] = {"origin": "browser", **({"orchestrator": True} if orchestrator else {})}
    if checked is not None:
        detail["analysis"] = checked.scope
    if captured:
        detail["captured"] = True
    detail.update({"imported": True} if imported else {})
    detail.update({} if handling is None else {"handling": handling})
    detail.update({} if early_compaction is None else {compaction.FIELD: early_compaction})
    detail.update({"todos": todos} if todos else {})
    return {**detail, **fields.initial(*ticket.stored())}


def _placed(
    connection: Connection,
    *,
    user: UUID,
    wg_id: UUID,
    requested: placement.Requested,
    captured: bool,
    waits: bool = False,
) -> tuple[Any, Decision | None]:
    """The stored placement of a new task and the decision for its main session; a captured task has none
    (ADR-107), and the canary of a release (`waits`) gets no device before its rollout names one (ADR-1821 section
    13, `agent_hub.scheduler.canary`). Every other main session is left for the scheduler's worker right after the
    answer (`scheduler.core.AFTER_ANSWER`, ADR-2431 decision 9 as amended): the request decides no placement, and the
    worker places it by the rule of every waiting session (`agent_hub.scheduler.reschedule`), which reads what this
    request stores - the chosen device (`load.task_pin`), the pinned program (`load.runtime_of`), the person's model
    (`load.task_model`) and the hold of a canary (`load.held`). A chosen device is still checked here, so its refusal
    stays the request's answer (`placement.for_new_task`)."""
    pin = placement.for_new_task(connection, user, wg_id, requested)
    if captured:
        return pin, None
    if waits:
        return pin, NoPlacement(DEVICE_OFFLINE)
    return pin, AFTER_ANSWER


def _org_handling(
    connection: Connection, wg_id: UUID, named: str | None, *, captured: bool, special: bool, switches: Switches
) -> tuple[UUID, str]:
    """The organization of a new task and the handling it is stored with (`handling_task.for_new_task`), known before
    its combination: an `orchestrator` task does not run the third agent program (ADR-1012 section 7)."""
    org_id = cast(UUID, rights.wg_org(connection, wg_id))
    return org_id, handling_task.for_new_task(
        connection, org_id, named, captured=captured, special=special, switches=switches
    )


def _role_model(
    context: HubContext,
    connection: Connection,
    org_id: UUID,
    handling: str,
    model_id: str | None,
    *,
    captured: bool,
    pinned: Combination | None,
) -> tuple[str | None, bool]:
    """The model a new task is stored with and whether the hub chose it (ADR-1012 sections 1 and 4): a task that gets
    its main session now (its prompt or `start`) and has no chosen model - neither the person's nor that of its
    workgroup's default combination, which `_pin_for_new_task` gave it (ADR-1027) - gets the organization's role model
    of its `handling` where its combination `pinned` allows it (`agent_hub.handling.settings.fits`); a captured task
    gets it with its first agent (`handling_task.on_first_start`), the hosted orchestrator's task and an analysis
    (`captured` stands for all three) never."""
    if captured:
        return model_id, False
    model = handling_task.start_model(
        connection,
        org_id,
        handling,
        model_id,
        switches=context.config.features,
        catalog=context.config.model_catalog,
        pinned=pinned,
    )
    return model, model != model_id


def _captured(
    events: Sequence[dict[str, Any]],
    *,
    start: bool,
    analysis: Mapping[str, Any] | None,
    orchestrator: bool,
    imported: bool,
) -> bool:
    """Whether the request captures a task without an agent (only the `task.meta`, no `start`), after the checks of
    the request's form that need no database: `start` takes only the `task.meta` and never an analysis or the hosted
    orchestrator, a captured task is no analysis, and only a captured task may be `imported` (`400 request_invalid`
    with the pointer)."""
    if start and (len(events) != 1 or analysis is not None or orchestrator):
        raise HubError("request_invalid", detail={"pointers": ["/start"]})
    captured = len(events) == 1 and not start
    if captured and analysis is not None:
        raise HubError("request_invalid", detail={"pointers": ["/analysis"]})
    if imported and not captured:
        raise HubError("request_invalid", detail={"pointers": ["/imported"]})
    return captured


def _require_named(
    connection: Connection,
    user: UUID,
    wg_id: UUID,
    given: Given,
    root_key: bytes,
    *,
    handling: str,
    modes: Sequence[str],
) -> bool:
    """The GitHub identity the request names must be one the person may choose here (`identities.require_choice`), and
    an analysis needs its features on the organization's devices (`analysis.request.require_features`). Returns the
    choice of the earlier compaction to store for a task that opens with `handling` and `modes`
    (`compaction.check_new_task`, which refuses to switch it on for an orchestrator)."""
    if given.github_identity is not None:
        identities.require_choice(connection, given.github_identity, user, wg_id=wg_id, root_key=root_key)
    if given.analysis is not None:
        analysis_request.require_features(connection, cast(UUID, rights.wg_org(connection, wg_id)), root_key)
    return compaction.check_new_task(
        given.early_compaction, hosted=given.orchestrator, handling=handling, modes=tuple(modes)
    )


def _canary_of(
    connection: Connection, principal: Principal | None, wg_id: UUID, given: Given, *, captured: bool, handling: str
) -> UUID | None:
    """The row of the release request the new task is the canary of (`canary.require`), None for every other task. A
    canary is an ordinary task with its prompt: never captured, started without a prompt, an analysis or the hosted
    orchestrator, without a device of the person's choice (the rollout names it) and handled by one session (`400
    request_invalid` with the pointer); no agent that acts as a session creates one (`403 mode_needs_instruction`)."""
    if given.release_request is None:
        return None
    refused = {
        "/release_request": captured or given.start or given.analysis is not None or given.orchestrator,
        "/placement": given.requested is not None and not isinstance(given.requested, str),
        "/handling": handling == handling_settings.ORCHESTRATOR,
    }
    pointers = [pointer for pointer, holds in refused.items() if holds]
    if pointers:
        raise HubError("request_invalid", detail={"pointers": pointers})
    if principal is None or not full_access(connection, principal):
        raise HubError("mode_needs_instruction")
    return canary.require(connection, cast(UUID, principal.principal_id), wg_id, given.release_request)


def _check_review(
    connection: Connection,
    principal: Principal | None,
    given: Given,
    *,
    captured: bool,
    handling: str,
    modes: bool,
    todos: bool,
) -> None:
    """The form of a task that is a review of a release (`review_page`), nothing for every other one: an ordinary task
    with its prompt like a canary (`_canary_of`), which is no canary itself and takes no working mode, whose driver
    would write into it, no to-dos, whose texts its session reads, and no orchestrator session, when the request names
    one; without a name it is handled by one session (`400 request_invalid` with the pointer). A
    person starts one, and so does the person's agent with full access - connected by the person or the hosted
    orchestrator - with the person's own grant (`review_page.start`); no agent that acts as a session does (`403
    mode_needs_instruction`), so that no session orders its own review."""
    if given.release_review is None:
        return
    special = given.start or given.analysis is not None or given.orchestrator or given.release_request is not None
    refused = {
        "/release_review": captured or special,
        "/placement": given.requested is not None and not isinstance(given.requested, str),
        "/handling": handling == handling_settings.ORCHESTRATOR,
        "/modes": modes,
        "/todos": todos,
    }
    pointers = [pointer for pointer, holds in refused.items() if holds]
    if pointers:
        raise HubError("request_invalid", detail={"pointers": pointers})
    if principal is None or not full_access(connection, principal):
        raise HubError("mode_needs_instruction")


def _release_of(
    connection: Connection,
    principal: Principal | None,
    wg_id: UUID,
    given: Given,
    *,
    captured: bool,
    handling: str,
    modes: bool,
    todos: bool,
) -> UUID | None:
    """What the new task has to do with a release: the request it is the canary of (`_canary_of`), after the form of
    a review (`_check_review`); None for every other task."""
    _check_review(connection, principal, given, captured=captured, handling=handling, modes=modes, todos=todos)
    return _canary_of(connection, principal, wg_id, given, captured=captured, handling=handling)


def create_task(
    context: HubContext,
    user: UUID,
    task_id: UUID,
    wg_id: UUID,
    events: Sequence[dict[str, Any]],
    *,
    requested: placement.Requested = None,
    github_identity: UUID | None = None,
    author: str | None = None,
    analysis: Mapping[str, Any] | None = None,
    modes: Sequence[str] = (),
    principal: Principal | None = None,
    ticket: Ticket | None = None,
    orchestrator: bool = False,
    start: bool = False,
    model_id: str | None = None,
    imported: bool = False,
    handling: str | None = None,
    combination: pinning.Requested = pinning.NONE,
    todos: Sequence[dict[str, Any]] = (),
    release_request: str | None = None,
    release_review: review_page.Asked | None = None,
    early_compaction: bool | None = None,
) -> Outcome:
    """`POST /v1/tasks` (module docstring); `requested` is the chosen device and VM of the request (or
    `placement.AUTOMATIC`), `author` the
    author of the events (the user's own-identity agent, ADR-082; default the user), `analysis` the request's
    analysis (ADR-097), `modes` the working modes the creating person chooses and `principal` the request's principal
    (ADR-098 section 3, `agent_hub.modes.choice`), `ticket` its ticket fields (ADR-107), `orchestrator` the user's
    hosted orchestrator (ADR-320: only in the user's private organization, exactly one per user, ADR-763: `409
    orchestrator_unavailable` with reason `exists` for a second one; with the built-in profile `orchestrator`; never
    captured or an analysis).
    `events` holds the `task.meta` and the `prompt`, or only the
    `task.meta` of a captured task: no session, no scheduler decision, state `idle`, status `todo`. `start` (KONZEPT
    E-56, ADR-544: the window of the agent tool) takes only the `task.meta` and starts the main session all the same,
    without a first prompt: the agent program waits in its terminal for the person, who attaches to it and types (never
    with an analysis or for the hosted orchestrator, `400 request_invalid` at `/start`). `model_id` is the task's model
    (KONZEPT E-65, ADR-641 section 1; null: the owner's default), a model the catalog allows for some access kind
    (`400 params_invalid` at `/model_id`, `agent_hub.models.allowed.check`); its main session goes only to a device
    that announced `task.model`, else the task waits `device_outdated` (`agent_hub.scheduler.load.with_model`, ADR-641
    section 2 as amended 2026-12-12). `imported` (ADR-455 section 7): a
    captured task from a bulk import, recorded in its audit row (`400 request_invalid` with the pointer `/imported`
    for any other task). `handling` (ADR-1012 section 1, `agent_hub.handling.task`): how the task is handled, checked
    for its form (`400 request_invalid` at `/handling`), stored by the rule of that section and named in the audit
    row; a task with its prompt or `start` and no `model_id` stores the organization's role model. `combination`
    (ADR-1027, only while the feature `multi_agent` is on; the route refuses it otherwise): the task's agent program,
    provider family and access kind, else its workgroup's default - stored with the task and kept for its whole life
    (`agent_hub.agents.pinning`). `todos` (switch `task_todos`; the route refuses the field while it is off): the sealed
    `task.todo` texts of the task's first to-dos, origin `order` (docs/platform/pull-request-records.md, "How the
    to-do list is built"), stored with the task's events in the one `append_events` and as to-dos at positions 1 to n
    in this transaction (`order_todo_ids`, `records.store.add_order_todos`: `created_by` the signing `author`,
    `text_event_id` the text's event); an ID of an existing to-do is
    `409 conflict` with the reason `todo_exists` and nothing is created; the answer names their event results as
    `todos`. `release_request`: the task is the canary of this release request (`agent_hub.release.canary`,
    `_canary_of`) and waits without a device. `release_review`: the task is this review of a release pull request
    (`_check_review`, `_start_review_and_modes`), placed like every task, without a working mode,
    to-dos or a link of the pull request. `early_compaction` (ADR-5798, `agent_hub.sessions.compaction`): the choice
    of the earlier compaction, on without one, stored with the task for its sessions; naming it on for a task that opens
    with an orchestrator is `403 forbidden` (reason `orchestrator`)."""
    now = context.clock()
    fields_given = ticket or Ticket()
    given = Given(
        github_identity=github_identity,
        requested=requested,
        analysis=None if analysis is None else dict(analysis),
        ticket=fields_given,
        orchestrator=orchestrator,
        start=start,
        model_id=model_id,
        imported=imported,
        handling=handling,
        combination=combination,
        early_compaction=early_compaction,
        release_request=release_request,
        release_review=release_review,
    )
    actor = Actor("user", user)
    switches = context.config.features
    captured = _captured(events, start=start, analysis=analysis, orchestrator=orchestrator, imported=imported)
    # the hosted orchestrator's task and an analysis are always handled by one session (ADR-1012 section 1)
    named = handling_task.requested(
        handling, captured=captured, special=orchestrator or analysis is not None, switches=switches
    )
    with (
        _concurrent(),
        context.pool.connection() as connection,
        connection.transaction(),
    ):
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg_id, write=True)
        for position, (event, kind) in enumerate(zip(events, KINDS[: len(events)], strict=True)):
            check_event(event, f"/events/{position}", kind, task_id, wg_id)
        todo_ids = _order_todos(events, todos, task_id, wg_id, switches)
        known = connection.execute("SELECT 1 FROM hub.task WHERE id = %s", (task_id,)).fetchone()
        if known is not None:
            return Outcome(
                body=_replayed_create(
                    connection, user, task_id, wg_id, events, given=given, todos=todos, todo_ids=todo_ids
                )
            )
        _lock_hosted(connection, user, orchestrator=orchestrator)
        # checked against the hub's time only for a new task: a late retry still gets the stored answer
        checked = None if analysis is None else analysis_request.parse(analysis, now)
        check_model(context.config.model_catalog, model_id)
        org_id, stored_handling = _org_handling(
            connection,
            wg_id,
            named,
            captured=captured,
            # a review of a release is one session's work, whatever the organization preselects
            special=orchestrator or analysis is not None or release_review is not None,
            switches=switches,
        )
        early = _require_named(
            connection, user, wg_id, given, context.config.platform_root_key, handling=stored_handling, modes=modes
        )
        _lock_and_check_fields(connection, org_id, fields_given)
        release = _release_of(
            connection,
            principal,
            wg_id,
            given,
            captured=captured,
            handling=stored_handling,
            modes=bool(modes),
            todos=bool(todos),
        )
        stored = append_events(
            connection,
            [*events, *todos],
            author or str(user),
            now=now,
            root_key=context.config.platform_root_key,
            created_tasks={str(task_id): str(wg_id)},
        )
        again = _stored_again(
            connection,
            stored,
            user=user,
            task_id=task_id,
            wg_id=wg_id,
            events=events,
            given=given,
            todos=todos,
            todo_ids=todo_ids,
        )
        if again is not None:
            return Outcome(body=again)
        # after `append_events`, so the audit lock comes before the access lock a choice of the hub takes
        # (`agent_hub.agents.choice`): it counts every placement and choice before it, and those after it count it
        pinned, model_id = _pin_for_new_task(
            context,
            connection,
            user=user,
            wg_id=wg_id,
            combination=combination,
            model_id=model_id,
            orchestrator=orchestrator,
            # a captured task, an analysis, a task handled by an orchestrator session and a window of the agent tool
            # (E-56, ADR-544) run the first and the second program, never the third (ADR-1027 section 13)
            limited=captured or analysis is not None or stored_handling == handling_settings.ORCHESTRATOR,
            window=start,
            # the hosted orchestrator's task and an analysis get no role model (`_role_model`)
            handling=None if orchestrator or analysis is not None else stored_handling,
            starts=not captured,
            now=now,
        )
        # no placement in the request (ADR-2431 decision 9 as amended): the main session waits for the scheduler's
        # worker, which places it right after the answer; only a person's model filters that placement, a role model is
        # a preference (ADR-1012 section 4, `load.task_model` reads `model_by_role`)
        pin, decision = _placed(
            connection,
            user=user,
            wg_id=wg_id,
            requested=requested,
            captured=captured,
            waits=release is not None,
        )
        state = IDLE if captured else SCHEDULING
        model_id, by_role = _role_model(
            context,
            connection,
            org_id,
            stored_handling,
            model_id,
            captured=captured or orchestrator or analysis is not None,
            pinned=pinned,
        )
        inserted = connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at,"
            " github_identity, analysis, agent_profile, status, urgency, assignee_id, topic_id, model_id, handling,"
            " model_by_role, early_compaction, opener_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
            " %s, %s, %s, %s, %s, %s,"
            # the author of the first `task.meta`, as the reader would look it up (`agent_hub.costs.attribution`)
            f" {first_meta('%s', '%s')}) ON CONFLICT (id) DO NOTHING RETURNING id",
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
                model_id,
                stored_handling,
                by_role,
                early,
                task_id,
                wg_id,
            ),
        ).fetchone()
        if inserted is None:  # a concurrent create of the same task_id with other events committed first
            raise HubError("id_conflict")
        connection.execute(
            "INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id) VALUES (%s, 1, %s, NULL, %s, %s)",
            (task_id, state, now, user),
        )
        _store_pin_and_todos(connection, (task_id, org_id, UUID(author or str(user))), pinned, todo_ids, now)
        task = TaskRow(task_id, org_id, wg_id, user, state, None)
        audit(
            connection,
            actor,
            "task.create",
            task,
            now,
            detail=_create_detail(
                checked,
                fields_given,
                captured=captured,
                orchestrator=orchestrator,
                imported=imported,
                handling=named,
                early_compaction=early_compaction,
                todos=len(todo_ids or ()),
            ),
        )
        # before the session exists, so no placement ever sees a canary without its hold; nothing for every other task
        canary.attach(connection, release, task_id, org=org_id, wg=wg_id, user=user, now=now)
        placement.store_for_new_task(connection, user, (task_id, org_id, wg_id), pin, now=now)
        outcome = Outcome(body={}, stored=stored)
        # after `append_events`, so the audit lock comes before the pull request's row
        _start_review_and_modes(
            context,
            connection,
            release_review,
            principal=principal,
            user=user,
            task=task,
            modes=modes,
            now=now,
            effects=outcome.effects,
            starts=decision is not None,
        )
        if decision is None:
            # a captured task's attention record: `done/idle`, no agent works on it (ADR-107 section 6, ADR-108)
            attention_store.refresh(connection, task_id, now, outcome.effects)
            watched.created(connection, switches, task, fields_given.assignee_id, now=now, effects=outcome.effects)
            outcome.effects.org_frame(org_id, "task", rows.task_json(connection, task_id) or {})
            outcome.body = {
                "task": rows.task_json(connection, task_id),
                "session": None,
                **_event_results(stored, len(events)),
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
        )
        if decision is AFTER_ANSWER:
            after_answer(outcome.effects, wg_id)
        watched.created(connection, switches, task, fields_given.assignee_id, now=now, effects=outcome.effects)
        outcome.body = {
            "task": rows.task_json(connection, task_id),
            "session": _session_answer(connection, str(session_id)),
            **_event_results(stored, len(events)),
        }
    return outcome


@contextmanager
def _concurrent() -> Iterator[None]:
    """The answer of a create that a concurrent writer made impossible, never a failure
    (`agent_hub.workitems.store.concurrent`): a deadlock or a serialization failure the database chose this transaction
    for is `409 conflict` (`hierarchy`), with or without a topic. A create with a topic takes `KEY_LOCK` and meets the
    previous hub code's triggers; one without a topic takes no advisory lock of `LOCK_ORDER`, but still the rows of
    `append_events`, the organization's task counter and the audit lock, so it is answered the same way. The rank of
    every new task comes from the organization's task counter row, which the insert locks already; once it has no head
    left, the create is `409 conflict` (`rank`, `agent_hub.boards.ranks.inserting`)."""
    from agent_hub.boards import ranks  # noqa: PLC0415 - the boards area imports this module
    from agent_hub.workitems import store as trees  # noqa: PLC0415 - the hierarchy's area imports this module

    with ranks.inserting(), trees.concurrent():
        yield


def _lock_and_check_fields(connection: Connection, org_id: UUID, fields_given: Ticket) -> None:
    """Step 2 of `agent_hub.workitems.store.LOCK_ORDER` before `append_events` takes the audit lock (the insert's
    trigger `task_key_assign` takes `KEY_LOCK` for a task with a topic, which this transaction then holds), then the
    checks of the new task's assignee and topic."""
    from agent_hub.workitems import store as trees  # noqa: PLC0415 - the hierarchy's area imports this module

    trees.lock_create(connection, org_id, fields_given.topic_id)
    fields.check_assignee(connection, org_id, fields_given.assignee_id, "/assignee_id")
    fields.check_topic(connection, org_id, fields_given.topic_id, "/topic_id")


def _pin_for_new_task(
    context: HubContext,
    connection: Connection,
    *,
    user: UUID,
    wg_id: UUID,
    combination: pinning.Requested,
    model_id: str | None,
    orchestrator: bool,
    limited: bool,
    window: bool,
    handling: str | None,
    starts: bool,
    now: datetime,
) -> tuple[Combination | None, str | None]:
    """The combination a new task is pinned to and its model (ADR-1027, `agent_hub.agents.pinning.for_new_task`):
    none and the model unchanged while the feature `multi_agent` is off. A model of a further program's family
    (`check_model`, `agent_hub.models.allowed.check_task`) only for a task pinned to that family: else `400
    params_invalid` at `/model_id`."""
    found: tuple[Combination | None, str | None] = (None, model_id)
    if context.config.features.enabled(MULTI_AGENT):
        found = pinning.for_new_task(
            connection,
            wg_id,
            combination,
            model_id,
            context.config.model_catalog,
            creator=pinning.Creator(
                user,
                context.config.platform_root_key,
                admin_on=context.config.features.enabled(ADMIN_PRIVATE_ACCESSES),
                now=now,
                handling=handling,
                starts=starts,
            ),
            orchestrator=orchestrator,
            limited=limited,
            window=window,
        )
    if found[0] is None or not found[0].further:
        check_catalog_model(context.config.model_catalog, found[1])
    return found


def _store_pin(connection: Connection, task_id: UUID, pinned: Combination | None, now: datetime) -> None:
    """Store the pinned combination of a new task (ADR-1027); nothing for a task without a pin."""
    if pinned is not None:
        pinning.store(connection, task_id, pinned, now)


def _store_pin_and_todos(
    connection: Connection,
    new: tuple[UUID, UUID, UUID],
    pinned: Combination | None,
    todo_ids: Sequence[tuple[UUID, UUID]] | None,
    now: datetime,
) -> None:
    """The rows a new task `(task, organization, signing author)` gets after its own: its pinned combination
    (`_store_pin`) and its to-dos of origin `order` (`records.store.add_order_todos`, switch `task_todos`; nothing
    without one), each with the ID of its text's event and, as `created_by`, the author who signed the creation and
    every one of its events (the person, or the person's agent with its own identity, ADR-082), so the text of each
    is the event its `text_event_id` names, whose author is its `created_by`; the responsible person stays the task's
    owner."""
    task_id, org_id, signer = new
    _store_pin(connection, task_id, pinned, now)
    if todo_ids:
        todo_store.add_order_todos(connection, org_id, task_id, todo_ids, by=signer, now=now)


def _order_todos(
    events: Sequence[dict[str, Any]], todos: Sequence[dict[str, Any]], task_id: UUID, wg_id: UUID, switches: Switches
) -> list[tuple[UUID, UUID]] | None:
    """The to-dos of origin `order` the creation carries while the switch `task_todos` is on (`order_todo_ids`), None
    while it is off. While it is on, the header ID of every event is checked before any lookup (`event_id`: `400
    request_invalid` at `/events/<i>/header/id`). The route refuses the field `todos` while the switch is off as an
    unknown field; a caller that hands texts all the same gets the same answer (`400 request_invalid`)."""
    if switches.enabled(TASK_TODOS):
        for position, event in enumerate(events):
            event_id(event, f"/events/{position}")
        return order_todo_ids(todos, task_id, wg_id)
    if todos:
        raise HubError("request_invalid", detail={"pointers": [""]})
    return None


def _stored_again(
    connection: Connection,
    stored: Sequence[StoredEvent],
    *,
    user: UUID,
    task_id: UUID,
    wg_id: UUID,
    events: Sequence[dict[str, Any]],
    given: Given,
    todos: Sequence[dict[str, Any]],
    todo_ids: Sequence[tuple[UUID, UUID]] | None,
) -> dict[str, Any] | None:
    """The answer of a repeated creation whose events `append_events` found stored already (`_replayed_create`), None
    when it stored them now; `409 id_conflict` when it found only some of them."""
    if not any(item.replayed for item in stored):
        return None
    if not all(item.replayed for item in stored):
        raise HubError("id_conflict")
    return _replayed_create(connection, user, task_id, wg_id, events, given=given, todos=todos, todo_ids=todo_ids)


def _event_results(stored: Sequence[StoredEvent], count: int) -> dict[str, Any]:
    """The event results of a new task's answer: `events` of its own `count` events and, after them, `todos` of the
    sealed texts of its to-dos of origin `order` (absent without one)."""
    results = [item.result() for item in stored]
    return {"events": results[:count], **({"todos": results[count:]} if len(results) > count else {})}


def waits_for_device(decision: Decision) -> bool:
    """The new main session waits for a device: no placement, with a reason of the category `waiting_for_device`
    (`agent_hub.scheduler.core.CATEGORIES`, the situation view of KOR-39)."""
    return isinstance(decision, NoPlacement) and CATEGORIES.get(decision.reason) == WAITING_FOR_DEVICE


def notify_waiting(connection: Connection, event_id: str, now: datetime) -> list[rules.Notification]:
    """`prompt.waiting_for_device` for a prompt routed to a session without an online device: the stored rows, whose
    `notification` frames the route publishes after the commit with the recipients' unread counts (`Outcome.notices`,
    `agent_hub.notifications.rules.publish_rows`)."""
    return rules.waiting_rule(connection, [event_id], now)


def _main(connection: Connection, task_id: UUID) -> SessionRow | None:
    row = connection.execute(
        "SELECT id, task_id, device_id, state FROM hub.session WHERE task_id = %s AND depth = 0"
        " ORDER BY created_at DESC, id DESC LIMIT 1 FOR NO KEY UPDATE",
        (task_id,),
    ).fetchone()
    return None if row is None else SessionRow(*row)


def task_for_write(connection: Connection, user: UUID, task_id: UUID) -> TaskRow:
    """The task if the user may write it (`404 not_found` unknown, `403 forbidden` without `task:write`)."""
    writable(connection, user, task_id)
    return cast(TaskRow, lock_task(connection, task_id))


def writable(connection: Connection, user: UUID, task_id: UUID) -> tuple[UUID, UUID]:
    """The check of `task_for_write` without the row lock (`404 not_found` unknown, `403 forbidden` without
    `task:write`): a path that takes locks before the task's row checks the right first (the fields route,
    `agent_hub.workitems.store.LOCK_ORDER`). `(workgroup, organization)` of the task, which never change."""
    found = connection.execute("SELECT wg_id, org_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    if found is None:
        raise HubError("not_found")
    rights.require(connection, user, rights.TASK_WRITE, wg_id=found[0], write=True)
    return found[0], found[1]


def _prompt_time(connection: Connection, context: HubContext, task_id: UUID) -> datetime:
    """Serialise the follow-up prompts of one task and give the receipt time (A-09).

    A transaction-level advisory lock per task is taken before any other lock (`add_prompt`, the withdrawal of a
    prompt in `agent_hub.tasks.queue` and the conflict watch's report in `agent_hub.contexts.watch` take it, each
    before any other lock, so it cannot invert the lock order of the tasks area), and the hub time is read only after
    it, always later than the newest main session (by one tick of PostgreSQL's microsecond resolution at least, so the
    order of the sessions never depends on their IDs). A prompt is thus never received before a main session that a
    concurrent follow-up created first, and it belongs to the session it was routed to (`agent_hub.sessions.prompts`).
    The one main session created outside this lock - by `prompts.carry_over` when the device ends a session (it holds
    the task lock, which is taken after this one, so it cannot take this lock without inverting the order) - can be
    created after this time was read; the prompt then belongs to the ended session and is carried over to that new
    one, so it is still delivered once and in order (only a replay of the request answers the ended session's ID)."""
    connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, str(task_id)))
    newest = cast(
        tuple[datetime | None],
        connection.execute(
            "SELECT max(created_at) FROM hub.session WHERE task_id = %s AND depth = 0", (task_id,)
        ).fetchone(),
    )[0]
    # a captured task has no main session before its first prompt (ADR-107)
    return context.clock() if newest is None else max(context.clock(), newest + TICK)


def _follow_up_placement(
    connection: Connection,
    task: TaskRow,
    main: SessionRow | None,
    now: datetime,
    *,
    plan: room.Plan | None,
    chosen_again: bool,
) -> tuple[prompts.Released | None, Decision]:
    """Where a follow-up's new main session goes: left for the scheduler's worker right after the answer
    (`scheduler.core.AFTER_ANSWER`, ADR-2431 decision 9 as amended), which places it by the rule of every waiting
    session (`agent_hub.scheduler.reschedule`: the task's pin, program and model, as `load.decide` judged it in the
    request before), except within `prompts.MOVE_COOLDOWN` after the end of a session a move released that created no
    next session (ADR-631 section 4, `prompts.pending_move`): then it is placed like that end would have placed it (the
    stored target first, `prompts.moved_to` with the room `plan` computed before the locks), and the task page shows the
    move with the device it was placed on (`prompts.follow_up`), which only that placement knows. `chosen_again`: the
    hub just chose the task's program again (`rechoice.after_failure`), so the stored target and the room `plan`, found
    for the program before, are void and the scheduler places it, as at that end (`prompts.carry_over`)."""
    move = None if main is None or task.state == "closed" else prompts.pending_move(connection, main.id, now)
    if move is not None:
        return move, prompts.moved_to(connection, task, move, now, plan=plan, chosen_again=chosen_again)
    return None, AFTER_ANSWER


def _start_progress(
    connection: Connection,
    task: TaskRow,
    actor: Actor,
    now: datetime,
    *,
    running_only: bool = False,
    told: tuple[Switches, Effects],
    first: bool = False,
    catalog: ModelCatalog | None = None,
) -> bool:
    """An agent starts on a prompt (a captured task's first, or a new one after the last ended): todo becomes
    inProgress, and a closed task reopens (completed becomes inProgress through the trigger `task_status`); either
    change is a row `task.fields` of the task's history (ADR-455 section 1) and tells the task's watchers
    (`told`: the hub's switches and the effects of the request; ADR-906 section 9). True when the task reopens. A
    prompt with `running_only` starts no agent: `409 orchestrator_unavailable` (module docstring, ADR-706). `first`
    for the task's first agent: a to-do becomes one session and gets its role model where its combination allows it
    (ADR-1012 section 1, `agent_hub.handling.task.on_first_start`, `catalog` the hub's model catalog)."""
    if running_only:
        # decided under the task lock and the prompt lock, and the stored event rolls back with the refusal
        raise HubError("orchestrator_unavailable", detail={"reason": "not_running"})
    if first:
        handling_task.on_first_start(connection, task, actor=actor, now=now, switches=told[0], catalog=catalog)
    reopen = task.state == "closed"
    if fields.start_progress(connection, task.id) or reopen:
        detail: dict[str, Any] = {"status": fields.IN_PROGRESS}
        if reopen:
            # a task reopened in a closed sprint leaves it (ADR-906 section 4, the trigger `task_reopen_sprint`)
            from agent_hub.workplan.task_fields import reopened  # noqa: PLC0415 - the sprints area imports this one

            detail.update(reopened(connection, task.id))
        audit(connection, actor, "task.fields", task, now, detail=detail)
        watched.status_moved(connection, told[0], task, user=cast(UUID, actor.id), now=now, effects=told[1])
    return reopen


def _lock_prompted(connection: Connection, task_id: UUID, prompt_id: UUID, now: datetime) -> TaskRow:
    """The task of a stored prompt (`prompt_id` its event), locked; a prompt of the owner's hosted orchestrator to a
    monitor is noted, so the end of the turn it starts is told back to the orchestrator
    (`agent_hub.monitorops.notices.asked`, ADR-940 section 7)."""
    task = cast(TaskRow, lock_task(connection, task_id))
    monitor_notices.asked(connection, task_id, prompt_id, now)
    return task


def _routed(connection: Connection, task_id: UUID, item: StoredEvent, session_id: str) -> dict[str, Any]:
    """The answer of a stored prompt routed to the main session `session_id`; a prompt of the owner's hosted
    orchestrator to a monitor is watched in that session (`agent_hub.monitorops.notices.asked_to`, ADR-940 section
    7)."""
    monitor_notices.asked_to(connection, task_id, UUID(str(item.id)), UUID(session_id))
    return {"scope_seq": item.scope_seq, "session_id": session_id}


def _to_live(
    connection: Connection,
    task: TaskRow,
    main: SessionRow,
    item: StoredEvent,
    *,
    now: datetime,
    window: int,
    effects: Effects,
) -> bool:
    """A prompt routed to the live main session `main` (module docstring): the hint `prompt` to its device; whether
    the prompt waits for a device. A session without a device waits with the task's scheduling reason; a started
    session on a device below the minimum runner version takes no new prompt (KONZEPT E-89): no hint, it waits like
    one on an offline device, and the failover sweep continues it on another device (`agent_hub.failover.outdated`)."""
    if main.device_id is None:
        # a person wrote: the platform's automatic attempt waits no longer for its time (HOT-51)
        recovery.hurry(connection, main.id, task.wg_id, effects)
        return CATEGORIES.get(task.state_reason or "") == WAITING_FOR_DEVICE
    if runner_version.withheld(runner_version.device_below(connection, main.device_id), main.state):
        return True
    hint: dict[str, Any] = {"session_id": str(main.id), "scope_id": item.scope_id, "scope_seq": item.scope_seq}
    if ACTING_AGENT.get() is not None:
        hint["via_agent"] = True
    effects.hint(main.device_id, PROMPT_HINT, hint)
    return not presence.is_online(connection, main.device_id, now, window)


def add_prompt(
    context: HubContext,
    user: UUID,
    task_id: UUID,
    event: dict[str, Any],
    *,
    author: str | None = None,
    running_only: bool = False,
) -> Outcome:
    """`POST /v1/tasks/{task}/prompts` (module docstring; `author` as for `create_task`; `running_only`: the prompt
    never starts a main session and never reopens the task)."""
    actor = Actor("user", user)
    with context.pool.connection() as connection, connection.transaction():
        found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
        if found is None:
            raise HubError("not_found")
        # a support person with a `write` release prompts in an existing task (ADR-096 section 4)
        rights.require(connection, user, rights.TASK_WRITE, wg_id=found[0], write=True, support_write=True)
        check_event(event, "/event", "prompt", task_id, found[0])
        now = _prompt_time(connection, context, task_id)
        # ADR-631 section 4: the room of a task waiting on a short device, computed before the audit lock
        # and the room of a follow-up after the end of a released session (`_follow_up_placement`)
        early, planned = (
            rebalance.prepare(connection, context.config, task_id, now),
            prompts.task_move_plan(connection, task_id, now),
        )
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
        task = _lock_prompted(connection, task_id, UUID(str(item.id)), now)
        outcome = Outcome(body={}, stored=stored)
        main = _main(connection, task_id)
        window = context.config.device_online_seconds
        held = (
            main is not None
            and task.state != "closed"
            # ADR-706: a `running_only` prompt to an ending main session is refused below, also while a move ends it
            and not (running_only and main.state in ENDING)
            and rebalance.on_prompt(connection, early, task, main, effects=outcome.effects)
        )
        if held:
            # ADR-631 section 3 step 1: the session is released for a move; its end creates the next session, which
            # takes this prompt (no session now, no prompt to the device)
            session_id = str(cast(SessionRow, main).id)
            waiting = False
            refresh_task(connection, task, now, actor, outcome.effects)
        elif main is None or main.state in ENDING or task.state == "closed":
            reopen = _start_progress(
                connection,
                task,
                actor,
                now,
                running_only=running_only,
                told=(context.config.features, outcome.effects),
                first=main is None,
                catalog=context.config.model_catalog,
            )
            # after a start without a model access, also of a task closed since, the hub chooses the program it chose
            # itself again
            failed = main is not None and main.state == "failed"
            chosen_again = failed and rechoice.after_failure(connection, task, now, any_device=True)
            move, decision = _follow_up_placement(connection, task, main, now, plan=planned, chosen_again=chosen_again)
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
            if move is not None:
                prompts.follow_up(
                    connection, task, move, decision, now=now, ended=cast(SessionRow, main).id, session_id=new_id
                )
            if decision is AFTER_ANSWER:
                # the worker that places it tells the prompt's author when it waits for a device (`reschedule._one`)
                after_answer(outcome.effects, task.wg_id)
            session_id = str(new_id)
            waiting = waits_for_device(decision)
        else:
            session_id = str(main.id)
            waiting = _to_live(connection, task, main, item, now=now, window=window, effects=outcome.effects)
            refresh_task(connection, task, now, actor, outcome.effects)
        if waiting:
            outcome.notices.extend(notify_waiting(connection, item.id, now))
        outcome.body = _routed(connection, task_id, item, session_id)
    return outcome


def stop_sessions(connection: Connection, task: TaskRow, now: datetime, actor: Actor, effects: Effects) -> None:
    """Every live session of a locked task: `stopping` with a stop hint, or `stopped` without a device
    (`stop_sessions_all` of the one task)."""
    stop_sessions_all(connection, [task], now, actor, effects)


def stop_sessions_all(
    connection: Connection,
    tasks: Sequence[TaskRow],
    now: datetime,
    actor: Actor,
    effects: Effects,
    *,
    audits: list[AuditRow] | None = None,
    derive: bool = True,
) -> None:
    """Every live session of locked, closed tasks (each once) as `stop_sessions` stops those of one, with the session
    rows locked in one statement (by task in the order given, then by ID) and the transitions to `stopping` stored
    together (`transitions.record_all`, ADR-1191: the tasks one report of their pull requests completes). A session
    without a device ends (`stopped`), which may change the task's attention record (its active subagents): a task with
    such a session stops its sessions one by one in their order, as before. `audits` takes the audit rows instead of
    appending them; `derive` False leaves the attention records of the tasks whose sessions stop together to the caller
    (`record_all`), which refreshes every closed task once after the stop (`completion._close_all`)."""
    ids = [task.id for task in tasks]
    found = connection.execute(
        "SELECT id, task_id, device_id, state FROM hub.session WHERE task_id = ANY(%b::uuid[])"
        " ORDER BY array_position(%b::uuid[], task_id), id FOR NO KEY UPDATE",
        (ids, ids),
    ).fetchall()
    live: dict[UUID, list[SessionRow]] = {task_id: [] for task_id in ids}
    for row in found:
        session = SessionRow(*row)
        if session.state not in FINAL:
            live[session.task_id].append(session)
    steps: list[Step] = []
    for task in tasks:
        sessions = live[task.id]
        if any(session.device_id is None for session in sessions):
            for session in sessions:
                state = STOPPED if session.device_id is None else STOPPING
                if hub_transition(connection, task, session, state, now, actor=actor, effects=effects, audits=audits):
                    _stop_hint(session, effects)
            continue
        steps += [Step(task, session, STOPPING, None, now, now) for session in sessions if allowed(session, STOPPING)]
    record_all(connection, steps, actor=actor, effects=effects, derive=derive, audits=audits)
    for each in steps:
        _stop_hint(each.session, effects)


def _stop_hint(session: SessionRow, effects: Effects) -> None:
    """The stop hint to the device of a session that is `stopping` now (nothing for one without a device)."""
    if session.device_id is not None:
        effects.hint(session.device_id, CONTROL_HINT, {"session_id": str(session.id), "action": "stop"})


def _own_unprompted(connection: Connection, user: UUID, task_id: UUID) -> None:
    """`409 conflict` unless `user` owns the task and it holds no prompt, which stays so until the transaction ends
    (module docstring)."""
    writable(connection, user, task_id)
    connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, str(task_id)))
    found = connection.execute(
        "SELECT owner_id, EXISTS (SELECT 1 FROM hub.event e WHERE e.task_id = t.id AND e.kind = 'prompt')"
        " FROM hub.task t WHERE t.id = %s",
        (task_id,),
    ).fetchone()
    owner, prompted = cast(tuple[UUID, bool], found)
    if owner != user or prompted:
        raise HubError("conflict", detail={"reason": "started" if owner == user else "owner"})


def close(context: HubContext, user: UUID, task_id: UUID, *, unprompted: bool = False) -> Outcome:
    """`POST /v1/tasks/{task}/close` (module docstring)."""
    now = context.clock()
    actor = Actor("user", user)
    with context.pool.connection() as connection, connection.transaction():
        if unprompted:
            _own_unprompted(connection, user, task_id)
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


def _end_parked(connection: Connection, task: TaskRow, now: datetime, effects: Effects) -> None:
    """A person stops a main session of a hosted orchestrator's task: what an ended session of it parked, on any device,
    ends with the order (ADR-940 section 7), so no session takes it over afterwards, not even one that runs before the
    stopped one has reported its end; the devices are told to delete the kept state."""
    gone = orchestrator.drop_parked_of_tasks_sent(connection, [task.id], now)()
    for user, agent in gone:
        effects.close_keys(user, [key_id_of(agent)])
    for device, parked in orchestrator.session_hints(connection, [agent for _user, agent in gone]):
        effects.hint(device, orchestrator.HINT, {"session_id": str(parked)})


def control(context: HubContext, user: UUID, session_id: UUID, action: str) -> Outcome:
    """`POST /v1/sessions/{session}/control` (`task:write`): the hint `session.control {session_id, action}` to the
    session's device and the audit row `session.control`. The hint may be lost, so neither action depends on it
    (`agent_hub.sessions.controls`): a `stop` moves a session with a device to `stopping` at once, which every
    reconcile of the device carries out, and an `interrupt` of a `working` session stays in the device state while the
    turn it was sent to lasts. A session that already ended is left alone; a session without a device has no runner to
    ask: `stop` ends it at once (`stopped`), `interrupt` does nothing. A `stop` of a hosted orchestrator's main session
    also ends what its task has parked (`_end_parked`), also when that session has already ended."""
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
                if action == "stop":
                    hub_transition(connection, task, session, STOPPING, now, actor=actor, effects=outcome.effects)
                outcome.effects.hint(session.device_id, CONTROL_HINT, {"session_id": str(session_id), "action": action})
            elif action == "stop":
                hub_transition(connection, task, session, STOPPED, now, actor=actor, effects=outcome.effects)
        if action == "stop" and hosted.is_hosted_session(connection, session_id):
            _end_parked(connection, task, now, outcome.effects)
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
