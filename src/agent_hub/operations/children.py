"""Child sessions of accepted `subagent.request` operations (03-api.md section 9, 05-runner.md section 13, ADR-017).

The hub creates the child in the registration's transaction, right after the decision `accepted`: a new session of the
parent's task on the device below (ADR-631 section 7, ADR-1284) and - until the runner's
transition names the VM it placed the child on, which may be another VM of the workgroup (ADR-075 addendum 9;
`outbox.handlers_session`) - the parent's VM, `parent_session_id` = the requesting session, `origin_operation_id` = the
operation, `depth` = parent depth + 1, owner = the task owner, agent `claude-code`, state `requested` with its first
transition. The trigger `session_agent_path` gives it its place below the main agent (`agent_path`, ADR-095 section 1;
the caller's task lock serialises the ordinals). It writes the audit row `session.requested` (actor: the requesting
session as `main_agent`/`subagent` on behalf of the child's `triggered_by`, `session_id` the child, `device_id` the
device; ADR-095 section 4) and records the `session` frame
for the org's browsers, the hint `session.start {session_id}` for the device (whose `GET /v1/device/state` lists the
child in `sessions`) and the task derivation (`refresh_task` as the device: the task's activity time and `task`
frame). The child's
`github_identity` is the one the registration names, else the parent session's (ADR-078 section 3); its `triggered_by`
is the operation's (ADR-083 section 2); its `agent_profile` the resolved snapshot of the profile the request named
(ADR-094 section 1; NULL: the child works with its parent's rights). The hub decides the model access of a child on its
parent's device in the same transaction (`agent_hub.models.access.decide_placed`, ADR-818 section 1: the access order,
the decision log and the log line `access.chosen`), because the parent's runner starts it from the registration
answer. A child placed on another device is started from that device's state, so its decision, its `session` frame, the
task derivation and the hint `session.start` follow right after the answer (ADR-1191 section 4, "accept and return"):
the registration keeps one open row of `hub.access_pending` with the trigger `child` (`agent_hub.models.pending`), the
notification worker carries it out (`agent_hub.sessions.child_retry.begin`), and the state of the child's device lists
the child only once that is done (`agent_hub.device.state.LIVE_SQL`). Either way the access is decided
on the device the child is placed on, for the model its request asked for when the
registration names one (`child_model`, kept as `session.requested_model`: a required model), else for the model of
the task owner's setting for subagents (`settings.subagent_model_id`, ADR-1032 section 2: read once here and kept as
`session.subagent_setting_model`, a required model before the task's; a later change of the setting changes no
existing child; not on a task handled by `orchestrator`, whose subagents keep the models of ADR-1012 section 4),
else for the task's or the owner's model. The caller holds the task row (lock order of
`agent_hub.sessions.taskstate`).

A child that takes the subagent setting needs a runner that starts it on the model the hub names: only one that
announced `model.access_order` takes `child_model` of the registration answer, and an older one does not even name the
model its request asked for. The hub treats it as it treats the task's model since the amendment of ADR-641 of
2026-12-12 (below): while the requesting device has not announced the feature, the registration denies that
`subagent.request` with `model_not_allowed` and creates no child (`child_device`), and a child placed on another
device goes only to one that announced it (`agent_hub.operations.placement.device_for`). So the child is never
started on another model (ADR-1032 section 6), and nobody else is held back: no setting is refused, and a request
that names its own `model_id` on an up-to-date device, or an owner without the setting, is not touched.

The child's device is chosen by `agent_hub.operations.placement.device_for` (ADR-631 section 7; always since ADR-1284,
the former hub switch `AGENT_HUB_CAPACITY_MOVE` is gone) under the audit lock the registration holds and the placement
lock the choice takes (`agent_hub.scheduler.occupancy`, "Lock order"), which books it there until that device reports
its start. A child bound to its parent's device chooses nothing and takes no placement lock. While the hub switch
`child_anywhere` is on (`src/agent_hub/features.json`): the first usable device with room in the one order of every
candidate, the parent's device judged like any other (rule E-92); with none the child is created without a device and
waits with its typed reason on its first transition, as a child on another device (`placement.Waits`; the sweep places
it), or the registration denies the request (`register.CHILD_CAPACITY_REFUSAL`). While it is off: the decision of before
(`placement._beside_parent`, `docs/platform/spec/03-api.md` section 4.6.2). A child placed on another device gets no VM
of its parent's, its `subagent.request` is recorded as its first instruction
(`agent_hub.operations.remote.record_start`), the hint `session.start` goes to its device and the hint `reconcile` to
its parent's, whose device state lists it in `remote_children`; the audit row keeps naming the parent's device, which
reported the request.

The task's model (ADR-641 section 2 as amended 2026-12-12): when the task's model is chosen and the parent's device has
not announced `task.model`, a subagent of such a parent is refused until the device is updated or the model cleared -
the registration denies the `subagent.request` with `model_not_allowed` and no child is created (`child_device`). It is
never placed on another device: the runner of such a device predates the remote-child machinery of ADR-631 section 7
(its decision parser refuses `child_elsewhere`). With a parent whose device runs the model,
`agent_hub.operations.placement.device_for` places the child only on a device that runs the model.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import review_child
from agent_hub.agents.combinations import Combination
from agent_hub.audit.agents import agent_kind
from agent_hub.crypto.ids import uuid7
from agent_hub.models import access, pending
from agent_hub.operations import placement, remote
from agent_hub.profiles.model import Profile
from agent_hub.profiles.store import snapshot
from agent_hub.scheduler import sessionvms
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import AGENT_KIND, START_HINT
from agent_hub.sessions.taskstate import Actor, TaskRow, audit, refresh_task
from agent_hub.usage import binding

Connection = psycopg.Connection[Any]


@dataclass(frozen=True)
class Parent:
    """The requesting session as far as its child needs it."""

    id: UUID
    device_id: UUID
    vm_id: str | None
    depth: int


def child_of(connection: Connection, operation_id: UUID) -> UUID | None:
    """The child session created for an operation, None for an operation without one: the first child, the session the
    parent holds - every next attempt of a refused child (`agent_hub.sessions.child_retry.start`) carries the same
    `origin_operation_id` with its `retry_of`, so it is never the answer (ADR-1191, #2220). One probe of the partial
    index `session_origin_first`, which holds the first children alone."""
    row = connection.execute(
        "SELECT id FROM hub.session WHERE origin_operation_id = %s AND retry_of IS NULL", (operation_id,)
    ).fetchone()
    return None if row is None else UUID(str(row[0]))


def setting_model(
    connection: Connection, owner: UUID, requested_model: str | None, task: UUID | None = None
) -> str | None:
    """The model a new child of the task `task` of `owner` takes from the owner's setting for subagents
    (`hub.user_settings.subagent_model_id`, ADR-1032 section 2): None for a child whose request named a model or for
    which the hub chose the executor model (`requested_model`, ADR-1012 section 4) - that one comes first -, for every
    child of a task handled by `orchestrator` (the models of its subagents are ADR-1012 section 4's, unchanged), and
    while the setting is null ("like the main agent") or the owner has no settings row."""
    if requested_model is not None:
        return None
    row = connection.execute(
        "SELECT u.subagent_model_id FROM hub.user_settings u WHERE u.user_id = %s AND NOT EXISTS"
        " (SELECT 1 FROM hub.task t WHERE t.id = %s AND t.handling = 'orchestrator')",
        (owner, task),
    ).fetchone()
    return None if row is None else row[0]


def child_device(
    connection: Connection,
    task: TaskRow,
    parent: Parent,
    now: datetime,
    *,
    requested_model: str | None = None,
    runtime: str | None = None,
    needs: str | None = None,
    own: bool = False,
    devices: Collection[str] | None = None,
) -> UUID | placement.Waits | None:
    """The device of the child of a `subagent.request` the registration is about to accept (module docstring), decided
    before the decision is written; None while the task's model is chosen and the parent's device has not announced
    `task.model` (`agent_hub.operations.placement.outdated_parent`), and likewise while the child would take the
    model of its owner's setting for subagents (`setting_model` for `requested_model`) and the parent's device has
    not announced `model.access_order` (`agent_hub.operations.placement.outdated_for_setting`): the registration
    denies the request. Else `agent_hub.operations.placement.device_for`, which places a child on the setting only on a
    device that announced the feature; whether it names a device now, a waiting decision (`placement.Waits`) or None -
    also for a parent's device below the minimum runner version (KONZEPT E-89, `placement.below_minimum`) - is its
    decision by the switch `child_anywhere` (`agent_hub.operations.placement`, module docstring). `runtime`, `needs`,
    `own` and `devices` name the child's own program and what opens its access (`placement.device_for`)."""
    setting = setting_model(connection, task.owner_id, requested_model, task.id) is not None
    # `device_for` answers None for both outdated parents first, so they are not asked here as well (ADR-1191)
    return placement.device_for(
        connection,
        task,
        parent.device_id,
        now,
        binding.online_window(),
        setting=setting,
        runtime=runtime,
        needs=needs,
        own=own,
        devices=devices,
    )


def create_child(
    connection: Connection,
    task: TaskRow,
    parent: Parent,
    operation_id: UUID,
    now: datetime,
    *,
    device: UUID | placement.Waits,
    effects: Effects,
    github_identity: str | None = None,
    triggered_by: UUID | None = None,
    agent_profile: Profile | None = None,
    requested_model: str | None = None,
    requested_by_role: bool = False,
    combination: Combination | None = None,
) -> UUID:
    """Create the child session of an accepted `subagent.request` on `device` (`child_device`; module docstring); its
    ID. `requested_by_role`: `requested_model` is the organization's executor model the hub chose for a subagent of an
    orchestrator task at any depth whose request named no model (ADR-1012 section 4), a preference, not a model the
    request asked for."""
    child = UUID(uuid7(int(now.timestamp() * 1000)))
    # a child that waits for a device (`placement.Waits`, routable): created without one, its reason on its first
    # transition, placed by the sweep (`agent_hub.sessions.child_retry`)
    waits = device if isinstance(device, placement.Waits) else None
    target = None if isinstance(device, placement.Waits) else device
    elsewhere = target != parent.device_id
    # no lock of the placements here (ADR-1191): the choice of a device took it already, and a child bound to its
    # parent's device chooses nothing, so a wait for it would change nothing (`occupancy`, "Lock order")
    # the owner's setting for subagents, read once and kept with the child (ADR-1032 section 2)
    from_setting = setting_model(connection, task.owner_id, requested_model, task.id)
    # the running session VM of its workgroup and program the child joins there, its parent's first (ADR-3028); the
    # registration holds the global audit lock, which every writer of a joined VM holds
    program = combination.program if combination is not None else sessionvms.program_of(connection, task.id)
    joins = (
        None
        if target is None
        else sessionvms.join(
            connection, task.wg_id, target, program, now, parent_vm=None if elsewhere else parent.vm_id
        )
    )
    # `parent_device_id`: the device the parent runs on, kept with every child it requests (a session's device never
    # changes once it is set); the partial index `session_waiting_parent_device` holds the waiting first children by it,
    # the bound of `placement.device_full`
    connection.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, vm_id, parent_session_id,"
        " parent_device_id, origin_operation_id, depth, state, agent_kind, created_at, triggered_by, github_identity,"
        " agent_profile, requested_model, requested_by_role, subagent_setting_model, join_vm_id, state_reason) VALUES"
        " (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'requested', %s, %s, %s, COALESCE(%s::uuid,"
        " (SELECT github_identity FROM hub.session WHERE id = %s)), %s, %s, %s, %s, %s, %s)",
        (
            child,
            task.id,
            task.org_id,
            task.wg_id,
            task.owner_id,
            target,
            joins if not elsewhere and joins == parent.vm_id else None,
            parent.id,
            parent.device_id,
            operation_id,
            parent.depth + 1,
            AGENT_KIND,
            now,
            triggered_by,
            github_identity,
            parent.id,
            snapshot(agent_profile),
            requested_model,
            requested_by_role,
            from_setting,
            joins,
            None if waits is None else waits.reason,  # why it waits, until it is placed (`child_retry.keep_reason`)
        ),
    )
    if waits is None:
        connection.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)"
            " VALUES (%s, 1, 'requested', NULL, %s, %s, NULL)",
            (child, now, now),
        )
    else:
        # only while the hub switch `child_anywhere` is on: the typed reason the child waits for (rule E-92)
        connection.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)"
            " VALUES (%s, 1, 'requested', %s, %s, %s, NULL)",
            (child, waits.reason, now, now),
        )
    audit(
        connection,
        Actor(agent_kind(parent.depth), parent.id),
        "session.requested",
        task,
        now,
        detail={"reason": None if waits is None else waits.reason, "model_access": None, "model_id": None},
        session_id=child,
        device_id=parent.device_id,
        target=("session", child),
        on_behalf_of=triggered_by,
    )
    if combination is not None:
        # a review subagent of the accepted second program (ADR-1882), or one that names no model and that the hub chose
        # the other program for (`choice.for_child`): its own combination, read by its access below, or, while it waits
        # without a device, by the sweep that places it (`child_retry.waiting_candidates`)
        review_child.pin(connection, child, combination, requested_model, now)
    if elsewhere:
        # ADR-631 section 7: the request is the child's first instruction there; the parent's device learns of it
        remote.record_start(connection, child, operation_id, now)
        effects.hint(parent.device_id, remote.RECONCILE_HINT, {})
    if elsewhere and target is not None:
        # its device starts the child from its device state, never from this answer: the access decision, the frames and
        # the hint `session.start` follow right after the answer (module docstring, `child_retry.begin`)
        pending.sessions(connection, effects, [child], access.CHILD, now)
        return child
    if target is not None:
        # the hub decides the model access of the child it places (ADR-818 section 1); a waiting one when it is placed
        access.decide_placed(connection, child, now, trigger=access.CHILD, effects=effects)
        effects.hint(target, START_HINT, {"session_id": str(child)})
    effects.org_frame(task.org_id, "session", rows.session_frame(connection, child))
    refresh_task(connection, task, now, Actor("device", parent.device_id), effects)
    return child
