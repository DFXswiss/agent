"""The next attempt of a subagent that a device refused for lack of capacity (the owner's order of 2026-12-15:
"abgelehnte Kinder auf ein anderes Gerät legen bzw. erneut versuchen, und der Session einen klaren Grund melden").

A runner fails a child session (depth > 0) `failed` with `capacity_exhausted` when it has no room for the child's VM
(05-runner.md section 3.4). Before, only the newest main session of a task got a next attempt
(`agent_hub.sessions.retry`); a refused child ended for good, and its parent learned only a bare `failed`. Now the hub
creates the child's next attempt in the transaction that stores the refusal (`agent_hub.sessions.transitions.apply`),
like the attempt of a main session:

- `planned` decides whether there is one: the refused child never worked (`first_working_at` NULL: a child refused on
  a resume after it worked keeps its end, its context lives on its VM), the task is open, its parent has not begun to
  end, and the parent's device announced `subagent.retry` (`agent_hub.device.features`): such a runner follows the
  chain of attempts (`agent_runner.subagents.retries`); for an older runner nothing changes; and another active device
  assigned to the workgroup announced it too (`other_device`): with none an attempt could never run, so the child ends
  `failed` with its reason and its parent's device learns that no attempt follows (`refused`);
- the attempt is a new child session of the same parent, operation, depth, owner, profile, identity and models, whose
  `retry_of` names the **first** child of the chain - the session ID the parent holds - and whose first transition
  `requested` carries the reason `capacity_exhausted` (audit `session.requested` by the hub with that reason);
- a review child of the second program (ADR-1882, `agent_hub.agents.review_child`) keeps what makes it one: its
  attempt takes over its own combination (`hub.session_combination`) in the same transaction, so its access, device
  state, relay and review scope (`review_child.out_of_scope`) read it as they read the refused child, and it goes only
  to a device that announced that program's runtime, at its creation and in the sweep. A task that has read production
  logs meanwhile gets no such attempt (ADR-775 section 3): the refusal ends the child with its reason. When no device
  of that program takes the attempt at its creation, it falls back instead (ADR-1882 amendment of 2026-12-23, reason
  `no_device`): the attempt is an ordinary child of the task on the base's `review2_model`, without the combination,
  placed as any child's attempt, and the task keeps the fallback (`agent_hub.agents.review2_fallback`);
- it is placed through the scheduler's candidates of the task (`agent_hub.scheduler.load.inputs`, judged for the task's
  model and program, and for the subagent setting as `agent_hub.operations.placement.device_for` judges a child): the
  first eligible device, the least strained first (`agent_hub.scheduler.core.room_key`, ADR-1284), with room for a
  child (`agent_hub.operations.placement.room`) that announced `subagent.retry` (`following`: an older runner refuses
  the attempt's fields) other than the parent's device.
  The refusing device is no candidate until its next heartbeat (`Candidate.refused`, `agent_hub.scheduler.load`), as
  for a main session's attempt. The parent's device is left out because its runner never starts a child it did not
  request itself (`subagent_not_requested`); the attempt runs as a child on another device (ADR-631 section 7: the
  request is its first instruction, `hub.child_prompt`, moved from the refused child, which never accepted it). With
  no such device the attempt waits without a device; `agent_hub.scheduler.reschedule` places it later by the same
  filter (`fitting`), never on its parent's device. The parent's device completed the `subagent.request` when the
  refused child's start ran there, so the moved request is listed to the attempt's device whatever the operation's
  state (`agent_hub.operations.remote.MOVED_REQUEST_SQL`);
- **limit**: the attempts of one chain count like the refusals in a row of a main session
  (`AGENT_HUB_CAPACITY_REFUSALS`): from the limit on the attempt is still created but waits and is not placed before
  `AGENT_HUB_REFUSAL_HOLD_SECONDS` (`session.not_before`), so the hub never retries endlessly fast; it is logged
  (`child_capacity_refusal_limit`);
- the parent's device learns of the attempt through its device state (`remote_children` with `retry_of`,
  `operation_id` and the `reason` it waits, `agent_hub.operations.remote.listing`) and the hint `reconcile`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import review2_fallback, review_child
from agent_hub.agents.combinations import RUNTIME_FEATURES
from agent_hub.capacity import room as capacity_room
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import SUBAGENT_RETRY, announced, outdated_devices
from agent_hub.models import access
from agent_hub.operations import placement
from agent_hub.scheduler import load, settings
from agent_hub.scheduler.core import Candidate, room_key
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import START_HINT
from agent_hub.sessions.taskstate import HUB, TaskRow, audit, refresh_task
from agent_hub.usage import binding

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.sessions.child_retry")
REASON = "capacity_exhausted"
ENDING = ("stopping", "stopped", "failed")
RECONCILE_HINT = "reconcile"
"""The hint that makes the parent's device read its device state now (`agent_hub.operations.remote.RECONCILE_HINT`;
not imported: that module imports the transitions, which import this one)."""


@dataclass(frozen=True)
class Plan:
    """The next attempt of a refused child (module docstring)."""

    refused: UUID
    first: UUID
    """The first child of the chain: the session ID the parent holds (`retry_of` of every attempt)."""
    parent_device: UUID
    setting: bool
    """The child took the model of its owner's setting for subagents (`subagent_setting_model`)."""
    held: bool
    """The chain reached the refusal limit: the attempt waits for the hold (module docstring)."""
    combined: bool = False
    """The refused child has its own combination (a review child of the second program, ADR-1882,
    `agent_hub.agents.review_child`): the attempt takes it over in the same transaction (`start`)."""
    runtime: str | None = None
    """The device feature of that own program: the attempt goes only to a device that announced it (`device_for`,
    `candidates`); None for every other child, which runs its task's program."""


def planned(connection: Connection, task: TaskRow, session_id: UUID, now: datetime) -> Plan | None:
    """The next attempt after the device refused the child `session_id` of the locked task, None when the refusal ends
    it (module docstring). Runs before the refusal is stored."""
    if task.state == "closed":
        return None
    # a main session has no parent: no row (the parent of a child requested it, so it runs on a device)
    row = connection.execute(
        "SELECT c.first_working_at IS NULL, COALESCE(c.retry_of, c.id), p.device_id, p.state,"
        " c.subagent_setting_model IS NOT NULL, sc.agent_program"
        " FROM hub.session c JOIN hub.session p ON p.id = c.parent_session_id"
        " LEFT JOIN hub.session_combination sc ON sc.session_id = c.id WHERE c.id = %s",
        (session_id,),
    ).fetchone()
    if row is None:
        return None
    fresh, first, parent_device, parent_state, setting, program = row
    # ADR-775 section 3: a task that read production logs gets no session of another program, so a review child of the
    # second program gets no next attempt either; it ends with its reason
    if not fresh or parent_state in ENDING or (program is not None and _logs_read(connection, task.id)):
        return None
    if not announced(connection, parent_device, SUBAGENT_RETRY):
        return None  # an older runner does not follow the chain: the refusal ends the child as before
    if not other_device(connection, task.wg_id, parent_device):
        return None  # no other device could ever take it: the child ends with its reason (Review 2 of #1310)
    attempts = cast(
        tuple[int],
        connection.execute(
            "SELECT count(*) FROM hub.session WHERE id = %s OR retry_of = %s", (first, first)
        ).fetchone(),
    )[0]
    return Plan(
        refused=session_id,
        first=UUID(str(first)),
        parent_device=UUID(str(parent_device)),
        setting=bool(setting),
        held=attempts >= settings.capacity_refusals(),
        combined=program is not None,
        runtime=None if program is None else RUNTIME_FEATURES.get(program),
    )


def _logs_read(connection: Connection, task_id: UUID) -> bool:
    """The task has read production logs (`agent_hub.agents.review_child.LOGS_READ`)."""
    row = connection.execute(review_child.LOGS_READ, (task_id,)).fetchone()
    return row is not None and bool(row[0])


OTHER_DEVICE = (
    "SELECT EXISTS (SELECT 1 FROM hub.wg_device a JOIN hub.device d ON d.id = a.device_id"
    " WHERE a.wg_id = %s AND a.unassigned_seq IS NULL AND a.device_id <> %s AND d.state = 'active'"
    " AND %s = ANY(d.features))"
)
"""Another active device assigned to the workgroup that announced `subagent.retry` (`other_device`)."""


def other_device(connection: Connection, wg_id: UUID, parent_device: UUID) -> bool:
    """Whether an attempt could ever be placed (module docstring): another active device assigned to the workgroup
    that announced `subagent.retry` - online or not, with room or not: the sweep places the attempt once it can. With
    none the attempt would wait for good while its parent is told a retry follows, so no attempt is made."""
    row = connection.execute(OTHER_DEVICE, (wg_id, parent_device, SUBAGENT_RETRY)).fetchone()
    return bool(cast(tuple[bool], row)[0])


def device_for(
    connection: Connection,
    task: TaskRow,
    parent_device: UUID,
    now: datetime,
    *,
    setting: bool = False,
    runtime: str | None = None,
) -> UUID | None:
    """The device of a child's attempt (module docstring): the first eligible candidate with room for a child that is
    not the parent's device - for a child that took the subagent setting (`setting`) only one that announced
    `model.access_order`, as `agent_hub.operations.placement.device_for`, and for a child of its own program
    (`runtime`, a review child of ADR-1882) only one that announced that program's runtime, as the child's own
    placement; None: none now, the attempt waits."""
    found = load.for_model(
        connection,
        load.inputs(connection, task.wg_id, now, binding.online_window(), owner=task.owner_id, task=task.id),
        load.task_model(connection, task.id),
    )
    # the least strained first (`room_key`, ADR-1284, as `placement.device_for`), the scheduler's order among equals:
    # the smallest occupancy of now once it takes the child (ADR-1452; the caller holds the task row)
    current = load.refreshed(connection, load.with_runtime(connection, found.candidates, runtime))
    judged = sorted(capacity_room.eligible(current, now), key=lambda pair: room_key(*pair))
    eligible = [item for item, _fit in judged]
    usable = fitting(connection, eligible, str(parent_device), now, setting=setting)
    return UUID(usable[0].device_id) if usable else None


def fitting(
    connection: Connection, candidates: list[Candidate], parent_device: str, now: datetime, *, setting: bool
) -> list[Candidate]:
    """The one filter of the devices of a child's attempt, at its creation (`device_for`) and in the sweep
    (`candidates`), in the candidates' order: announced `subagent.retry` (`following`), not the parent's device, room
    for a child (`agent_hub.operations.placement.room`) and - for a child that took the subagent setting (`setting`) -
    announced `model.access_order` (`agent_hub.operations.placement.outdated_for_setting`)."""
    return [
        item
        for item in following(connection, candidates)
        if item.device_id != parent_device
        and placement.room(connection, item, now)
        and not (setting and placement.outdated_for_setting(connection, UUID(item.device_id)))
    ]


def following(connection: Connection, candidates: list[Candidate]) -> list[Candidate]:
    """The candidates that announced `subagent.retry`, in their order: an older runner would refuse the field
    `retry_of` of the attempt in its device state and the parent's instructions that name the first child."""
    outdated = set(outdated_devices(connection, [item.device_id for item in candidates], SUBAGENT_RETRY))
    return [item for item in candidates if item.device_id not in outdated]


def _fallback(connection: Connection, plan: Plan) -> review2_fallback.Fallback | None:
    """The fallback of a refused review child of the second program whose attempt no device of its program takes now
    (ADR-1882 amendment of 2026-12-23, reason `no_device`): its preferred model's base model, None for a model that is
    no preferred Review 2 model."""
    row = connection.execute(
        "SELECT model_id FROM hub.session_combination WHERE session_id = %s", (plan.refused,)
    ).fetchone()
    found = None if row is None else review_child.preferred_of(str(row[0]))
    if row is None or found is None:
        return None
    program, base_model = found
    return review2_fallback.Fallback(
        model=base_model, preferred=str(row[0]), program=program, reason=review2_fallback.NO_DEVICE
    )


def _operation_of(connection: Connection, session: UUID) -> UUID | None:
    """The `subagent.request` the refused child was created for."""
    row = connection.execute("SELECT origin_operation_id FROM hub.session WHERE id = %s", (session,)).fetchone()
    return None if row is None or row[0] is None else UUID(str(row[0]))


def start(connection: Connection, task: TaskRow, plan: Plan, now: datetime, effects: Effects) -> UUID:
    """Create and place the next attempt of the refused child (after the refusal is stored, so the scheduler sees it);
    its ID. The caller holds the task row."""
    child = UUID(uuid7(int(now.timestamp() * 1000)))
    device = (
        None
        if plan.held
        else device_for(connection, task, plan.parent_device, now, setting=plan.setting, runtime=plan.runtime)
    )
    # ADR-1882 amendment of 2026-12-23: a review child of the second program that no device of its program takes now
    # falls back - its attempt is an ordinary child of the task on the base's `review2_model`
    # (a held attempt waits for its hold as an ordinary child, then is placed as any)
    fallback = _fallback(connection, plan) if plan.combined and device is None else None
    if fallback is not None and not plan.held:
        device = device_for(connection, task, plan.parent_device, now, setting=plan.setting)
    hold = now + timedelta(seconds=settings.refusal_hold_seconds()) if plan.held else None
    connection.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, vm_id, parent_session_id,"
        " origin_operation_id, depth, state, agent_kind, created_at, triggered_by, github_identity, agent_profile,"
        " requested_model, requested_by_role, subagent_setting_model, retry_of, not_before, placed_at)"
        " SELECT %s, task_id, org_id, wg_id, owner_id, %s, NULL, parent_session_id, origin_operation_id, depth,"
        " 'requested', agent_kind, %s, triggered_by, github_identity, agent_profile, COALESCE(%s, requested_model),"
        " requested_by_role, subagent_setting_model, %s, %s, %s FROM hub.session WHERE id = %s",
        (
            child,
            device,
            now,
            None if fallback is None else fallback.model,
            plan.first,
            hold,
            None if device is None else now,
            plan.refused,
        ),
    )
    if fallback is not None:
        review2_fallback.record(connection, task.id, fallback, now, _operation_of(connection, plan.refused))
    elif plan.combined:
        # a review child of the second program (ADR-1882): the attempt is the same child, so it keeps the refused
        # one's own combination - read before the task's pin by its access, device state, relay and scope
        connection.execute(
            "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
            " created_at) SELECT %s, agent_program, provider_family, access_kind, model_id, %s"
            " FROM hub.session_combination WHERE session_id = %s",
            (child, now, plan.refused),
        )
    connection.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)"
        " VALUES (%s, 1, 'requested', %s, %s, %s, NULL)",
        (child, REASON, now, now),
    )
    audit(
        connection,
        HUB,
        "session.requested",
        task,
        now,
        detail={"reason": REASON, "model_access": None, "model_id": None},
        session_id=child,
        device_id=plan.parent_device,
        target=("session", child),
    )
    # the request is the attempt's first instruction (ADR-631 section 7; every child has the `subagent.request` it was
    # created for); a refused child never accepted it, so its row moves to the attempt (no row is deleted, E-66)
    connection.execute(
        "INSERT INTO hub.child_prompt (operation_id, session_id, routed_at)"
        " SELECT origin_operation_id, id, %s FROM hub.session WHERE id = %s"
        " ON CONFLICT (operation_id) DO UPDATE SET session_id = EXCLUDED.session_id, routed_at = EXCLUDED.routed_at"
        " WHERE hub.child_prompt.accepted_at IS NULL AND hub.child_prompt.refusal IS NULL",
        (now, child),
    )
    if plan.held:
        LOG.warning("child_capacity_refusal_limit task_id=%s session_id=%s first=%s", task.id, child, plan.first)
    if device is not None:
        # the hub decides the model access of the child it places (ADR-818 section 1)
        access.decide_placed(connection, child, now, trigger=access.CHILD, effects=effects)
        effects.hint(device, START_HINT, {"session_id": str(child)})
        LOG.info("child_retry.placed session=%s first=%s device=%s", child, plan.first, device)
    effects.hint(plan.parent_device, RECONCILE_HINT, {})
    effects.org_frame(task.org_id, "session", rows.session_frame(connection, child))
    refresh_task(connection, task, now, HUB, effects)
    return child


def parent_device(connection: Connection, session_id: UUID | str) -> str | None:
    """The device a waiting child attempt is never placed on (`agent_hub.scheduler.reschedule`): its parent's device
    (the parent requested it, so it has one); None for a session that is no child attempt."""
    row = connection.execute(
        "SELECT p.device_id FROM hub.session c JOIN hub.session p ON p.id = c.parent_session_id"
        " WHERE c.id = %s AND c.retry_of IS NOT NULL",
        (session_id,),
    ).fetchone()
    return None if row is None else str(row[0])


def candidates(
    connection: Connection, session_id: UUID | str, found: list[Candidate], now: datetime
) -> list[Candidate] | None:
    """The candidates of a waiting child attempt (`agent_hub.scheduler.reschedule`), by the same filter as at its
    creation (`fitting`: announced `subagent.retry`, never its parent's device, room for a child, the subagent
    setting; and for a review child of its own program the devices that announced that program's runtime, as
    `device_for`); None for a session that is no child attempt."""
    parent = parent_device(connection, session_id)
    if parent is None:
        return None
    setting, program = cast(
        tuple[bool, str | None],
        connection.execute(
            "SELECT s.subagent_setting_model IS NOT NULL, sc.agent_program FROM hub.session s"
            " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id WHERE s.id = %s",
            (session_id,),
        ).fetchone(),
    )
    own = None if program is None else RUNTIME_FEATURES.get(program)
    return fitting(connection, load.with_runtime(connection, found, own), parent, now, setting=bool(setting))


def place(
    connection: Connection, task: TaskRow, session_id: UUID, device: UUID, *, now: datetime, effects: Effects
) -> None:
    """Place a waiting child attempt on `device` (`agent_hub.scheduler.reschedule`), as `start` places one: the hub
    decides its model access as for a child, the device gets `session.start` and the parent's device `reconcile`."""
    connection.execute("UPDATE hub.session SET device_id = %s, placed_at = %s WHERE id = %s", (device, now, session_id))
    access.decide_placed(connection, session_id, now, trigger=access.CHILD, effects=effects)
    effects.hint(device, START_HINT, {"session_id": str(session_id)})
    effects.hint(UUID(cast(str, parent_device(connection, session_id))), RECONCILE_HINT, {})  # an attempt: it has one
    LOG.info("child_retry.placed session=%s device=%s", session_id, device)
    effects.org_frame(task.org_id, "session", rows.session_frame(connection, session_id))
    refresh_task(connection, task, now, HUB, effects)
