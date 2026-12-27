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
  state and relay read it as they read the refused child (its operations are bounded by its `review` profile alone,
  like those of any review subagent, ADR-1882 as amended on 2026-12-23), and it goes only
  to a device that announced that program's runtime, at its creation and in the sweep - and while only a further
  subscription of the organization is usable, only to one that opens it. Its access is judged again at that moment by
  the rule of its request (`usable`, `agent_hub.agents.review_child.usable`): the attempt takes the combination found
  now with the device feature it needs (`agent_hub.agents.combinations.Combination.needs`), and when none is usable it
  falls back at once with that reason, `quota` or `credential` (`Plan.unusable`). A task that has read production
  logs meanwhile gets such an attempt like any other (ADR-775 section 3 as amended on 2026-12-23: the family of such a
  child, `openai`, is one of `agent_hub.agents.combinations.LOG_PROVIDERS` - the only family `hub.session_combination`
  admits). While the devices
  that could take the attempt are closed for new sessions, offline or full, it keeps its combination and waits like
  every attempt, also one held by the limit below; the sweep asks which feature its access needs then (`needed`). Only
  when no other device of the workgroup could ever start it (`startable`) it falls back (ADR-1882 amendments of
  2026-12-23 and 2026-12-26, reason `no_device`): the attempt is an ordinary child of the task on the base's
  `review2_model`, without the combination, placed as any child's attempt, and the task keeps the fallback
  (`agent_hub.agents.review2_fallback`);
- a subagent that names no model and that the hub chose the other program for (`agent_hub.agents.choice.for_child`)
  keeps its combination the same way, without a model and without a fallback to one: its access is not judged
  again, only the device feature it needs is. Only when no other device of the workgroup could ever start it the
  attempt is an ordinary child of the task, on the task's program;
- it is placed through the scheduler's candidates of the task (`agent_hub.scheduler.load.inputs`, judged for the task's
  model and program, and for the subagent setting as `agent_hub.operations.placement.device_for` judges a child): the
  first eligible device, the least strained first (`agent_hub.scheduler.core.room_key`, ADR-1284), with room for a
  child (`agent_hub.operations.placement.room`) that announced `subagent.retry` (`following`: an older runner refuses
  the attempt's fields) other than the parent's device.
  The order is the one of a child's first placement (`agent_hub.operations.placement.order`, rule E-92), so a child
  and its attempt are ordered alike whether the parent shares a device with them or not.
  The refusing device is no candidate until its next heartbeat (`Candidate.refused`, `agent_hub.scheduler.load`), as
  for a main session's attempt. The parent's device is left out because its runner never starts a child it did not
  request itself (`subagent_not_requested`): that is a limit of the runner's protocol, not a rule of the order, and it
  stays open as the rest of gap V5 of ADR-1774 until a runner feature lets the parent's device take a hub-placed
  attempt; the attempt runs as a child on another device (ADR-631 section 7: the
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

**A first child that waits since its registration** (`agent_hub.operations.placement.Waits`, rule E-92: no usable
eligible device had room, and no full or ineligible device is named instead) is placed by the same sweep and the same
`fitting`, with one difference of protocol: it is no attempt, so its device needs `capacity.move` (it takes a remote
child), not `subagent.retry`. It is placed only while its `subagent.request` lives (`accepted` or `executing`): the
parent's device waits for it in that operation (`agent_runner.subagents.remote.Remote.start`); once the operation ended
nothing starts it, and the sweep ends it `stopped` (`orphaned`); one that waited longer than `OVERDUE` it ends
`stopped` with `REASON`, before the parent's runner drops the request's parameters. It too never goes to its parent's
device (above).
Such a child is created only while the hub switch `child_anywhere` is on (`src/agent_hub/features.json`), and only then
does the sweep read every waiting child through `waiting` and `waiting_candidates`; while it is off, the sweep takes a
waiting attempt through `candidates` and `parent_device` with the lookups of before the switch (`fitting` reads the
bookings and features of all candidates at once, on and off). A first child left
waiting from a time the switch was on is then never placed and read by no request: the background job reads at most a
batch of them per pass from where its last pass stopped, oldest first (`leftovers`, one bounded statement, which it
also sends while the switch is on for the children older than `OVERDUE`,
`agent_hub.scheduler.reschedule.end_leftovers`), and ends each `stopped`, as `orphaned` once its request ended, else
with the reason `REASON` (`capacity_exhausted` of the closed list of session failure reasons: no device with room
took it, the same code as for an overdue child). Whether a request lives is read only while the
request's row is held, or under the global audit lock (`agent_hub.scheduler.reschedule`, "Locks"), so no state change
falls between that read and the decision; the sweep waits for neither and leaves a child for a later pass while another
transaction holds what it needs. It only tries a leftover's task and session rows as well
(`agent_hub.sessions.taskstate.try_lock_task`, `agent_hub.sessions.transitions.try_lock_session`) and passes over one
whose row another transaction holds.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, review2_fallback, review_child
from agent_hub.agents.combinations import RUNTIME_FEATURES, Combination
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import (
    CAPACITY_MOVE,
    MODEL_ACCESS_ORDER,
    SUBAGENT_RETRY,
    announced,
    other_announced,
    outdated_devices,
)
from agent_hub.features import ADMIN_PRIVATE_ACCESSES
from agent_hub.models import access
from agent_hub.operations import placement
from agent_hub.scheduler import load, sessionvms, settings
from agent_hub.scheduler.core import Candidate
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import START_HINT
from agent_hub.sessions.taskstate import HUB, TaskRow, audit, lock_task, refresh_task
from agent_hub.usage import binding

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.sessions.child_retry")
REASON = "capacity_exhausted"
ENDING = ("stopping", "stopped", "failed")
RECONCILE_HINT = "reconcile"
"""The hint that makes the parent's device read its device state now (`agent_hub.operations.remote.RECONCILE_HINT`;
not imported: that module imports the transitions, which import this one)."""


@dataclass(frozen=True)
class Reviewer:
    """A child with its own combination - a review child of the second program (ADR-1882), or a subagent the hub chose
    the other program for -: what decides whether its attempt has an access and which device feature that needs
    (`usable`)."""

    program: str
    kind: str
    """The access kind of its own combination: only a subscription may need a device feature (`needed`)."""
    model: str | None
    """The preferred Review 2 model; None for a subagent whose program the hub chose (`choice.for_child`), whose attempt
    keeps its combination and falls back to no other model (`usable`)."""
    org: UUID
    owner: UUID


def _reviewer(own: tuple[Any, Any, Any], org: Any, owner: Any) -> Reviewer | None:
    """The `Reviewer` of a child of the organization `org` and the owner `owner` with its own combination `own`
    (`agent_program`, `access_kind`, `model_id` of `hub.session_combination`); None for a child without one."""
    program, kind, model = own
    if program is None:
        return None
    named = None if model is None else str(model)
    return Reviewer(str(program), str(kind), named, UUID(str(org)), UUID(str(owner)))


def usable(connection: Connection, reviewer: Reviewer | None, now: datetime) -> tuple[Combination | None, str | None]:
    """The combination the child's attempt can run on now, or None with the reason why there is none
    (`review_child.usable`); `(None, None)` for every other child, without a statement. A subagent whose program the
    hub chose keeps its combination: only the device feature its access kind needs is read again, and without a usable
    access it waits on that program like every session whose access is used up."""
    if reviewer is None:
        return None, None
    known = settings.access()
    found, reason = review_child.usable(
        connection,
        reviewer.program,
        owner=reviewer.owner,
        org=reviewer.org,
        model=reviewer.model,
        now=now,
        admin_on=known is not None and known.features.enabled(ADMIN_PRIVATE_ACCESSES),
    )
    if reviewer.model is None:
        return (found if found is not None and found.kind == reviewer.kind else None), None
    return found, reason


def needed(connection: Connection, reviewer: Reviewer | None, now: datetime) -> str | None:
    """The device feature the access of a waiting attempt needs now besides its program's runtime, for the sweep
    (`Combination.needs`: `model.program_records` while only a further subscription of the organization is usable). None
    for every other child, for one on an API key, which needs no record of the organization, without a statement, and
    for one no combination of which is usable any more: it goes to a device of its program, whose access decision then
    judges it, as that of every session whose access ends while it waits."""
    if reviewer is None or reviewer.kind != combinations.SUBSCRIPTION:
        return None
    found, _reason = usable(connection, reviewer, now)
    return None if found is None else found.needs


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
    reviewer: Reviewer | None = None
    """The review child whose access was judged again (`usable`); None for every other child."""
    access: Combination | None = None
    """The combination its attempt can run on now, as a request would get it: a subscription, or the owner's API key
    once every one is used up; its `needs` is the device feature it needs besides `runtime`."""
    avoid: str | None = None
    """The device that refused the child, or never gave it a VM (`agent_hub.failover.watchdog`): the attempt goes to
    another one while one has room (ADR-2928)."""
    unusable: str | None = None
    """Why no combination is usable now (`quota`, `credential`): the attempt falls back with this reason (`start`)."""


def planned(connection: Connection, task: TaskRow, session_id: UUID, now: datetime) -> Plan | None:
    """The next attempt after the device refused the child `session_id` of the locked task, None when the refusal ends
    it (module docstring). Runs before the refusal is stored."""
    if task.state == "closed":
        return None
    # a main session has no parent: no row (the parent of a child requested it, so it runs on a device)
    row = connection.execute(
        "SELECT c.first_working_at IS NULL, COALESCE(c.retry_of, c.id), p.device_id, p.state,"
        " c.subagent_setting_model IS NOT NULL, c.owner_id, sc.agent_program, sc.access_kind, sc.model_id,"
        " c.device_id::text FROM hub.session c JOIN hub.session p ON p.id = c.parent_session_id"
        " LEFT JOIN hub.session_combination sc ON sc.session_id = c.id WHERE c.id = %s",
        (session_id,),
    ).fetchone()
    if row is None:
        return None
    fresh, first, parent_device, parent_state, setting, owner, program, kind, model, device = row
    if not fresh or parent_state in ENDING:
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
    reviewer = _reviewer((program, kind, model), task.org_id, owner)
    found, unusable = usable(connection, reviewer, now)
    return Plan(
        refused=session_id,
        first=UUID(str(first)),
        parent_device=UUID(str(parent_device)),
        setting=bool(setting),
        held=attempts >= settings.capacity_refusals(),
        combined=program is not None,
        runtime=None if program is None else RUNTIME_FEATURES.get(program),
        reviewer=reviewer,
        access=found,
        unusable=unusable,
        avoid=device,
    )


def other_device(connection: Connection, wg_id: UUID, parent_device: UUID) -> bool:
    """Whether an attempt could ever be placed (module docstring): another active device assigned to the workgroup
    that announced `subagent.retry` (`agent_hub.device.features.other_announced`) - online or not, with room or not:
    the sweep places the attempt once it can. With none the attempt would wait for good while its parent is told a
    retry follows, so no attempt is made."""
    return other_announced(connection, wg_id, parent_device, SUBAGENT_RETRY)


def of_task(connection: Connection, task: TaskRow, now: datetime, *, own: bool = False) -> list[Candidate]:
    """The candidates of the task's children, before `device_for` keeps those one child can run on: `start` reads them
    once for the attempt and for its fallback (ADR-1191). Without their disk reservations: nothing before
    `load.refreshed` judges them, and it reads them after the placement lock (as `placement.device_for`). `own`: also
    those that do not run the task's program, for a child with its own combination (`load.inputs`)."""
    return load.for_model(
        connection,
        load.inputs(
            connection,
            task.wg_id,
            now,
            binding.online_window(),
            owner=task.owner_id,
            task=task.id,
            reserved_now=False,
            own=own,
        ),
        load.task_model(connection, task.id),
    ).candidates


def device_for(
    connection: Connection,
    task: TaskRow,
    parent_device: UUID,
    now: datetime,
    *,
    setting: bool = False,
    runtime: str | None = None,
    needs: str | None = None,
    avoid: str | None = None,
    read: list[Candidate] | None = None,
) -> UUID | None:
    """The device of a child's attempt (module docstring): the first eligible candidate with room for a child that is
    not the parent's device - for a child that took the subagent setting (`setting`) only one that announced
    `model.access_order`, as `agent_hub.operations.placement.device_for`, and for a child of its own program
    (`runtime`, a review child of ADR-1882) only one that announced that program's runtime and what its access needs
    (`needs`), as the child's own placement; `avoid` (`Plan.avoid`) only when no other one has room. `read`: the
    candidates the caller read already in this transaction for the same `now` (`of_task`); absent: read here. Their
    occupancy and disk reservations are read here in either case, after the placement lock (`load.refreshed`). None:
    none now, the attempt waits."""
    found = of_task(connection, task, now) if read is None else read
    # the one order of a child's candidates (`placement.order`, rule E-92): the least strained first (`room_key`,
    # ADR-1284), the scheduler's order among equals - the smallest occupancy of now once it takes the child, the lowest
    # load score, the turn of the round (ADR-1452; the caller holds the task row); a child of its own program only on
    # the devices that run it (ADR-1882)
    running = load.with_runtime(connection, load.with_runtime(connection, found, runtime), needs)
    current = load.refreshed(connection, running)
    usable = fitting(connection, placement.order(current, now), str(parent_device), now, setting=setting)
    chosen = next((item for item in usable if item.device_id != avoid), usable[0] if usable else None)
    return None if chosen is None else UUID(chosen.device_id)


def fitting(
    connection: Connection,
    candidates: list[Candidate],
    parent_device: str,
    now: datetime,
    *,
    setting: bool,
    attempt: bool = True,
) -> list[Candidate]:
    """The one filter of the devices of a child placed after its registration, at an attempt's creation (`device_for`)
    and in the sweep (`candidates`), in the candidates' order: for an attempt announced `subagent.retry` (`following`),
    for a first child that waits since its registration (`attempt` False, `agent_hub.operations.placement.Waits`)
    announced `capacity.move` (it takes a remote child; the field `retry_of` is not sent for it); not the parent's
    device (protocol: the parent's runner starts only a child it requested itself, ADR-1774 gap V5 (a)); room for a
    child (`agent_hub.operations.placement.with_room`) and - for a child that took the subagent setting (`setting`) -
    announced `model.access_order` (`agent_hub.operations.placement.outdated_for_setting`). Each condition is read for
    all candidates at once (`following`, `placement.with_room`), so its statements do not grow with the number of
    candidates (ADR-1191)."""
    taking = following(connection, candidates, SUBAGENT_RETRY if attempt else CAPACITY_MOVE)
    others = [item for item in taking if item.device_id != parent_device]
    if setting:
        others = following(connection, others, MODEL_ACCESS_ORDER)
    return placement.with_room(connection, others, now)


def following(connection: Connection, candidates: list[Candidate], feature: str) -> list[Candidate]:
    """The candidates that announced `feature`, in their order, in one statement: `subagent.retry` for an attempt (an
    older runner would refuse the field `retry_of` of the attempt in its device state and the parent's instructions
    that name the first child), `capacity.move` for a first child that waits since its registration (it takes a remote
    child, ADR-1284 decision 6), `model.access_order` for a child that took the subagent setting (`fitting`)."""
    outdated = set(outdated_devices(connection, [item.device_id for item in candidates], feature))
    return [item for item in candidates if item.device_id not in outdated]


def _fallback(
    connection: Connection, plan: Plan, reason: str = review2_fallback.NO_DEVICE
) -> review2_fallback.Fallback | None:
    """The fallback of a refused review child of the second program (ADR-1882 amendment of 2026-12-23) with its
    `reason` - no access of it is usable now (`Plan.unusable`), or no device could ever start its attempt
    (`no_device`, `startable`): its preferred model's base model, None for a model that is no preferred Review 2
    model."""
    row = connection.execute(
        "SELECT model_id FROM hub.session_combination WHERE session_id = %s", (plan.refused,)
    ).fetchone()
    found = None if row is None or row[0] is None else review_child.preferred_of(str(row[0]))
    if row is None or found is None:
        return None
    program, base_model = found
    return review2_fallback.Fallback(model=base_model, preferred=str(row[0]), program=program, reason=reason)


def startable(connection: Connection, task: TaskRow, plan: Plan, needs: str | None) -> bool:
    """Whether another device of the workgroup could ever start the attempt of a child with its own combination: one
    that announced `subagent.retry`, the runtime of the child's own program and what its access needs (`needs`), and
    that the scheduler's conditions that do not depend on the moment let through
    (`agent_hub.scheduler.load.other_structural`) - closed for new sessions, offline or full now or not, as
    `agent_hub.operations.placement.other_mover` asks it for a first child."""
    asked = (SUBAGENT_RETRY, plan.runtime, needs)
    return load.other_structural(
        connection, task.wg_id, plan.parent_device, [item for item in asked if item is not None]
    )


def _operation_of(connection: Connection, session: UUID) -> UUID | None:
    """The `subagent.request` the refused child was created for."""
    row = connection.execute("SELECT origin_operation_id FROM hub.session WHERE id = %s", (session,)).fetchone()
    return None if row is None or row[0] is None else UUID(str(row[0]))


def start(connection: Connection, task: TaskRow, plan: Plan, now: datetime, effects: Effects) -> UUID:
    """Create and place the next attempt of the refused child (after the refusal is stored, so the scheduler sees it);
    its ID. The caller holds the task row."""
    child = UUID(uuid7(int(now.timestamp() * 1000)))
    # ADR-1882 amendments of 2026-12-23 and 2026-12-26: a review child of the second program that has no usable access
    # now, or that no other device could ever start, falls back - its attempt is an ordinary child of the task on the
    # base's `review2_model`; while its devices are only closed for new sessions, offline or full, or while it is held,
    # it keeps its own combination and waits as any attempt
    fallback = None if plan.unusable is None else _fallback(connection, plan, plan.unusable)
    needs = None if plan.access is None else plan.access.needs
    device: UUID | None = None
    ordinary = False
    # read once for the attempt and its fallback, which chooses again from the same candidates (a held attempt chooses
    # no device)
    found = [] if plan.held else of_task(connection, task, now, own=plan.combined)
    if fallback is None and not plan.held:
        device = device_for(
            connection,
            task,
            plan.parent_device,
            now,
            setting=plan.setting,
            runtime=plan.runtime,
            needs=needs,
            avoid=plan.avoid,
            read=found,
        )
    if fallback is None and plan.combined and device is None and not startable(connection, task, plan, needs):
        fallback = _fallback(connection, plan)
        # a subagent the hub chose its program for: an ordinary child of its task, whose program some device may run
        ordinary = plan.reviewer is not None and plan.reviewer.model is None
    if (fallback is not None or ordinary) and not plan.held:
        # on the task's program, which the candidates of a child with its own combination were not asked for
        running = load.with_runtime(connection, found, load.runtime_of(connection, task.id))
        device = device_for(
            connection, task, plan.parent_device, now, setting=plan.setting, avoid=plan.avoid, read=running
        )
    hold = now + timedelta(seconds=settings.refusal_hold_seconds()) if plan.held else None
    joins = None
    if device is not None:
        # the running session VM of its workgroup and program the attempt joins there (ADR-3028): the refused child's
        # program, or its task's for a fallback and for an ordinary child of the task
        own = plan.refused if fallback is None and not ordinary else None
        program = sessionvms.program_of(connection, task.id, own)
        joins = sessionvms.join(connection, task.wg_id, device, program, now)
    connection.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, vm_id, parent_session_id,"
        " origin_operation_id, depth, state, agent_kind, created_at, triggered_by, github_identity, agent_profile,"
        " requested_model, requested_by_role, subagent_setting_model, retry_of, not_before, placed_at, join_vm_id)"
        " SELECT %s, task_id, org_id, wg_id, owner_id, %s, NULL, parent_session_id, origin_operation_id, depth,"
        " 'requested', agent_kind, %s, triggered_by, github_identity, agent_profile, COALESCE(%s, requested_model),"
        " requested_by_role, subagent_setting_model, %s, %s, %s, %s FROM hub.session WHERE id = %s",
        (
            child,
            device,
            now,
            None if fallback is None else fallback.model,
            plan.first,
            hold,
            None if device is None else now,
            joins,
            plan.refused,
        ),
    )
    if fallback is not None:
        review2_fallback.record(connection, task.id, fallback, now, _operation_of(connection, plan.refused))
    elif ordinary:
        LOG.info("child_retry.task_program session=%s first=%s", child, plan.first)
    elif plan.reviewer is not None and plan.access is not None:
        # its access was judged again: the combination found now, read by the attempt's access, device state and relay
        review_child.pin(connection, child, plan.access, plan.reviewer.model, now)
    elif plan.combined:
        # a child with its own combination (ADR-1882, ADR-1027): the attempt is the same child, so it keeps the refused
        # one's own combination - read before the task's pin by its access, device state and relay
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
    (the parent requested it, so it has one); None for a session that is no child attempt. The statement of `develop`,
    read only while the hub switch `child_anywhere` is off (`candidates`, `place`): on, the sweep reads the parent's
    device of every waiting child with `waiting` and hands it to `place`."""
    row = connection.execute(
        "SELECT p.device_id FROM hub.session c JOIN hub.session p ON p.id = c.parent_session_id"
        " WHERE c.id = %s AND c.retry_of IS NOT NULL",
        (session_id,),
    ).fetchone()
    return None if row is None else str(row[0])


def candidates(
    connection: Connection, session_id: UUID | str, found: list[Candidate], now: datetime
) -> list[Candidate] | None:
    """The candidates of a waiting child attempt (`agent_hub.scheduler.reschedule`) while the hub switch
    `child_anywhere` is off, by the same filter as at its creation (`fitting`: announced `subagent.retry`, never its
    parent's device, room for a child, the subagent setting; and for a review child of its own program the devices
    that announced that program's runtime and what its access needs, as `device_for`); None for a session that is no
    child attempt. While the switch is on, the sweep reads `waiting` and takes `waiting_candidates` instead."""
    parent = parent_device(connection, session_id)
    if parent is None:
        return None
    setting, org, owner, program, kind, model = cast(
        tuple[Any, ...],
        connection.execute(
            "SELECT s.subagent_setting_model IS NOT NULL, s.org_id, s.owner_id, sc.agent_program, sc.access_kind,"
            " sc.model_id FROM hub.session s"
            " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id WHERE s.id = %s",
            (session_id,),
        ).fetchone(),
    )
    running = load.with_runtime(connection, found, None if program is None else RUNTIME_FEATURES.get(program))
    needs = needed(connection, _reviewer((program, kind, model), org, owner), now)
    return fitting(connection, load.with_runtime(connection, running, needs), parent, now, setting=bool(setting))


WAITING_SQL = (
    "SELECT p.device_id::text, c.retry_of IS NOT NULL, c.subagent_setting_model IS NOT NULL,"
    " o.state IN ('accepted', 'executing'), sc.agent_program, c.created_at, sc.access_kind, sc.model_id, c.org_id,"
    " c.owner_id FROM hub.session c"
    " JOIN hub.session p ON p.id = c.parent_session_id JOIN hub.operation o ON o.id = c.origin_operation_id"
    " LEFT JOIN hub.session_combination sc ON sc.session_id = c.id WHERE c.id = %s"
)
"""A child's parent's device, whether it is an attempt, whether it took the subagent setting, whether its
`subagent.request` still lives, its own program (a review child of ADR-1882) and its creation (`Waiting.overdue`) - one
statement by primary keys (`waiting`), run for every waiting session while the hub switch `child_anywhere` is on,
and while it is off only for a first child left from a time it was on (`LEFTOVER_SQL`), which the sweep ends. The
sweep runs it while it holds the request's row in share mode (`agent_hub.scheduler.reschedule._request_held`), which the
writers of an operation's state lock for their change (`agent_hub.outbox.handlers_operation.handle`,
`agent_hub.operations.jobs`), or under the global audit lock, so the liveness it reads holds until its commit."""

LEFTOVER_SQL = (
    "SELECT s.id, s.task_id, s.created_at FROM hub.session s"
    " WHERE s.device_id IS NULL AND s.state = 'requested' AND s.parent_session_id IS NOT NULL AND s.retry_of IS NULL"
    " AND (s.created_at, s.id) > (%s, %s) ORDER BY s.created_at, s.id LIMIT %s"
)
"""The next first children without a device after a position (`leftovers`), at most the limit, of every workgroup:
only the hub switch `child_anywhere` creates such a child (`agent_hub.operations.placement.Waits`), so while it is off
each one is left from a time it was on. Read only by the background job (`agent_hub.scheduler.reschedule.end_leftovers`:
while the switch is off for every such child, while it is on for the ones older than `OVERDUE`), in the order of the
partial index `session_waiting_first` (`created_at`, `id` of the first children that wait without a device, hub
migration `20261223212858_session_waiting_first`), which holds nothing else:
the position is the index's own condition and nothing filters after it - no workgroup and no task state, which the
caller's transaction checks per child (`reschedule._turn`) -, so the statement reads at most the limit of entries
whatever the number of children left and of other sessions."""
BEGINNING = (datetime(1970, 1, 1, tzinfo=UTC), UUID(int=0))
"""The position before every first child (`leftovers`): the oldest come first."""

OVERDUE = timedelta(hours=12)
"""How long a first child waits for a device at most while the switch `child_anywhere` is on (rule E-92, Review 2 of
#2046 at 76f27565, finding 2): an older one is ended `stopped` with `REASON` instead of placed - by every pass that
holds its rows (`Waiting.overdue`, `agent_hub.scheduler.reschedule._waiting`: the job, the signal thread and a
request's pass alike, Review 2 of #2046 at 0420519e, finding 2) and by the job's own batch of the oldest
(`agent_hub.scheduler.reschedule.end_leftovers`) -, so its parent's request fails before the parent's runner drops the
request's parameters (`agent_runner.subagents.remote.KEEP_PARAMS`, 24 h) - with room for the wait of the device it
would start on (`agent_runner.subagents.remote.PARAMS_CEILING_S`, 1 h), as a test ties them. 12 h: a figure for the
owner's decision."""


def leftovers(connection: Connection, after: tuple[datetime, UUID], limit: int) -> list[tuple[UUID, UUID, datetime]]:
    """The next `limit` first children without a device after the position `after` (`created_at`, `id`; `BEGINNING`
    for the oldest), as (session, task, `created_at`), oldest first (`LEFTOVER_SQL`, one statement)."""
    rows = connection.execute(LEFTOVER_SQL, (*after, limit)).fetchall()
    return [(UUID(str(row[0])), UUID(str(row[1])), row[2]) for row in rows]


@dataclass(frozen=True)
class Waiting:
    """What the sweep needs of a waiting child (`waiting`), read once per child and pass."""

    parent_device: str
    attempt: bool
    """The hub's next attempt after a refusal (`retry_of`), else a first child that waits since its registration."""
    setting: bool
    live: bool
    """Its `subagent.request` is still `accepted` or `executing`."""
    runtime: str | None
    """The device feature of its own program (a review child of the second program, ADR-1882): it goes only to a
    device that announced it, as at its creation (`Plan.runtime`); None for a child of its task's program."""
    created_at: datetime
    """Its creation (`hub.session.created_at`), from which `overdue` counts its wait."""
    reviewer: Reviewer | None = None
    """What decides the device feature its access needs besides that runtime (`needed`)."""

    def overdue(self, now: datetime) -> bool:
        """A first child that has waited `OVERDUE` or longer at the hub time `now`: the pass that holds its rows ends it
        instead of placing it (`agent_hub.scheduler.reschedule._waiting`), as the job's batch of the oldest ends one
        created at or before `now - OVERDUE` (`agent_hub.scheduler.reschedule.end_leftovers`). An attempt waits by the
        rules of its own (ADR-075 section 7), never by this."""
        return not self.attempt and now - self.created_at >= OVERDUE

    @property
    def orphaned(self) -> bool:
        """A first child whose `subagent.request` ended: its parent's device no longer waits for it and nothing would
        start it, so the sweep ends it (`agent_hub.scheduler.reschedule`) instead of leaving it `requested` - which
        would keep its parent's task busy (`agent_hub.operations.remote.busy`) and list it to the parent's device for a
        request that is gone - whether the hub switch `child_anywhere` is on or off. An attempt's request was completed
        by its parent's device on purpose (module docstring), so this never ends an attempt."""
        return not self.attempt and not self.live


def waiting(connection: Connection, session_id: UUID | str) -> Waiting | None:
    """The waiting child `session_id` (`Waiting`, one statement, `WAITING_SQL`); None for a session that is no child.
    Called while the hub switch `child_anywhere` is on (`agent_hub.scheduler.reschedule`, which hands its
    `parent_device` to `place`), and while it is off only for a leftover (`leftovers`); the sweep holds the
    child's request meanwhile (`WAITING_SQL`)."""
    row = connection.execute(WAITING_SQL, (session_id,)).fetchone()
    if row is None:
        return None
    runtime = None if row[4] is None else RUNTIME_FEATURES.get(row[4])
    reviewer = _reviewer((row[4], row[6], row[7]), row[8], row[9])
    return Waiting(str(row[0]), bool(row[1]), bool(row[2]), bool(row[3]), runtime, row[5], reviewer)


def waiting_candidates(
    connection: Connection, child: Waiting, found: list[Candidate], now: datetime
) -> list[Candidate]:
    """The candidates of a waiting child that is not orphaned (`agent_hub.scheduler.reschedule`, while the hub switch
    `child_anywhere` is on) - an attempt after a refusal, or a first child that waits since its registration
    (`agent_hub.operations.placement.Waits`) - by the same filter as at its creation (`fitting`), and for a review
    child of its own program only the devices that announced that program's runtime and what its access needs, as
    `device_for` (ADR-1882)."""
    own = load.with_runtime(connection, found, child.runtime)
    own = load.with_runtime(connection, own, needed(connection, child.reviewer, now))
    return fitting(connection, own, child.parent_device, now, setting=child.setting, attempt=child.attempt)


def place(
    connection: Connection,
    task: TaskRow,
    session_id: UUID,
    device: UUID,
    *,
    parent: str | None,
    now: datetime,
    effects: Effects,
) -> None:
    """Place a waiting child - an attempt or a first child that waited since its registration - on `device`
    (`agent_hub.scheduler.reschedule`), as `start` places one: the hub decides its model access as for a child, the
    device gets `session.start` and the parent's device `reconcile`. `parent`: the parent's device as `waiting` read it
    (the switch `child_anywhere` on); None while it is off, and the parent's device of the
    attempt is read here as `develop` reads it (`parent_device`)."""
    program = sessionvms.program_of(connection, task.id, session_id)
    joins = sessionvms.join(connection, task.wg_id, device, program, now)  # ADR-3028: the running VM it joins there
    connection.execute(
        "UPDATE hub.session SET device_id = %s, placed_at = %s, join_vm_id = %s WHERE id = %s",
        (device, now, joins, session_id),
    )
    access.decide_placed(connection, session_id, now, trigger=access.CHILD, effects=effects)
    found = parent if parent is not None else cast(str, parent_device(connection, session_id))  # an attempt has one
    effects.hint(UUID(found), RECONCILE_HINT, {})
    LOG.info("child_retry.placed session=%s device=%s", session_id, device)
    _announce(connection, task, session_id, device, now=now, effects=effects)


def _announce(
    connection: Connection, task: TaskRow, session_id: UUID, device: UUID, *, now: datetime, effects: Effects
) -> None:
    """What follows once the access of a child placed on another device than its parent's is decided: the hint
    `session.start` for its device, the `session` frame and the derivation of its task."""
    effects.hint(device, START_HINT, {"session_id": str(session_id)})
    effects.org_frame(task.org_id, "session", rows.session_frame(connection, session_id))
    refresh_task(connection, task, now, HUB, effects)


BEGIN_SQL = (
    "SELECT s.state, s.device_id, EXISTS (SELECT 1 FROM hub.session_access a WHERE a.session_id = s.id)"
    " FROM hub.session s WHERE s.id = %s"
)
"""The state and device of a child whose start was left for after its registration's answer, and whether the hub has
decided its access meanwhile (`begin`)."""


def begin(connection: Connection, session_id: UUID, now: datetime, effects: Effects) -> None:
    """What the registration of a `subagent.request` left for right after its answer (ADR-1191 section 4,
    `agent_hub.operations.children.create_child`) for a first child placed on another device than its parent's: the hub
    decides its model access and announces it (`_announce`). Called by the notification worker and its job
    (`agent_hub.models.pending.decide`), whose open row keeps the child out of its device's state until this
    transaction commits (`agent_hub.device.state.LIVE_SQL`), so no device starts a child without its order. The task
    row is locked first, after the global audit lock (`lock_task`), as every writer of the task's sessions does, so the
    state read here holds until the commit. A child that is stopped or ended meanwhile gets no decision: nothing starts
    it. An order another decision recorded meanwhile (its device connected anew, `access.adopt`) stays."""
    [(task_id,)] = connection.execute("SELECT task_id FROM hub.session WHERE id = %s", (session_id,)).fetchall()
    task = cast(TaskRow, lock_task(connection, task_id))
    [(state, device, decided)] = connection.execute(BEGIN_SQL, (session_id,)).fetchall()
    if state != "requested" or device is None:
        return
    if not decided:
        access.decide_placed(connection, session_id, now, trigger=access.CHILD, effects=effects)
    _announce(connection, task, session_id, UUID(str(device)), now=now, effects=effects)
