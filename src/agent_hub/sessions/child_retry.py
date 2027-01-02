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
  chain of attempts (`agent_runner.subagents.retries`); for an older runner nothing changes; and a device could ever
  take the attempt (`other_device`): another active device assigned to the workgroup that announced it too, or the
  parent's device once it announced `subagent.beside`. With none an attempt could never run, so the child ends `failed`
  with its reason and its parent's device learns that no attempt follows (`refused`);
- the same holds for a child whose start the hub ended because it did not come up (`stalled`,
  `agent_hub.failover.watchdog`, ADR-2928): `planned` takes the reason, which the attempt's first transition names;
- and for a child whose start a restart of its device's runner cut off (`device_shutdown`, `SHUTDOWN`): the runner
  that comes back fails every child it finds in a start state without a start task, all of them in one burst, and
  none of them ran. `agent_hub.sessions.transitions.apply` asks `planned` for it unless the hub wanted the child
  stopped (`stopping`), as the watchdog does for `stalled`. One more condition holds for this reason: the parent's
  device announced `subagent.retry_reasons`, so its runner holds the parent's ping for a local child with this end
  until the hub's decision is listed; an older runner pings at once, so for it the end stays the child's end. The
  device that restarted is alive again and is a candidate like every other one; the attempt goes to another one
  while one has room (`Plan.avoid`), as after the other two reasons. The outbox stores at most one such end per
  transaction (`agent_hub.outbox.process.part_of`), so the attempts of a burst never share one;
- the attempt is a new child session of the same parent, operation, depth, owner, profile, identity and models, whose
  `retry_of` names the **first** child of the chain - the session ID the parent holds - and whose first transition
  `requested` carries the reason of the end before it, `capacity_exhausted`, `stalled` or `device_shutdown` (audit
  `session.requested` by the hub with that reason);
- a review child of the second program (ADR-1882, `agent_hub.agents.review_child`) keeps what makes it one: its
  attempt takes over its own combination (`hub.session_combination`) in the same transaction, so its access, device
  state and relay read it as they read the refused child (its operations are bounded by its `review` profile alone,
  like those of any review subagent, ADR-1882 as amended on 2026-12-23), and it goes only
  to a device that announced that program's runtime, at its creation and in the sweep - and while only a further
  subscription of the organization is usable, only to one that opens it. Its access is judged again at that moment by
  the rule of its request (`usable`, `agent_hub.agents.review_child.usable`): the attempt takes the combination found
  now with the device feature it needs and the devices that open it (`agent_hub.agents.combinations.Combination.needs`
  and `devices`: for a record of the operator's pool alone the platform devices), and when none is usable it
  falls back at once with that reason, `quota`, `credential` or `no_device` (`Plan.unusable`). A task that has read
  production
  logs meanwhile gets such an attempt like any other (ADR-775 section 3 as amended on 2026-12-23: the family of such a
  child, `openai`, is one of `agent_hub.agents.combinations.LOG_PROVIDERS`, like the first
  program's `claude`). While the devices
  that could take the attempt are closed for new sessions, offline or full, it keeps its combination and waits like
  every attempt, also one held by the limit below; the sweep asks what its access needs then (`needed`). Only
  when no device of the workgroup could ever start it (`startable`; the parent's own one counts as soon as it announced
  `subagent.beside`) it falls back (ADR-1882 amendments of 2026-12-23, 2026-12-26 and 2026-12-29, reason `no_device`):
  the attempt is an ordinary child of the task on the base's
  `review2_model`, without the combination, placed as any child's attempt, and the task keeps the fallback
  (`agent_hub.agents.review2_fallback`);
- a reviewer of the preferred model that runs its task's own combination (`review_child.Kept`, `Reviewer.keeps`) stores
  none and is judged and placed the same way: its attempt goes only to a device that opens its access now, its
  parent's included, and falls back with a combination of the first program, since the task's pin does not allow the
  base's model. In a test workgroup it has no such fallback, as at its request: the task's one VM holds the sessions of
  one program, so it ends there instead (`_ends`);
- a subagent that names no model and that the hub chose the other program for (`agent_hub.agents.choice.for_child`)
  keeps its combination the same way, of either program, without a model and without a fallback to one. It goes, at its
  creation and in the sweep, only where its first placement would take it now (`opening`,
  `agent_hub.agents.choice.again`): of the devices with room for it those that can use the access of its program that
  wins among them, so never one whose runner refused that access or that does not open it. While only devices without
  room, offline or closed ones open one, it waits. Only when no device of the workgroup could ever start it
  (`startable`) the attempt is an ordinary child of the task, on the task's program; one that waits already is then
  placed as before, and its access decision names what is missing. A Review 1 with the implementer's program as its own
  combination (`agent_hub.agents.implementer`) is judged the same way, but it never runs the task's program: once no
  device could ever start it, it ends (`_ends`);
- it is placed through the scheduler's candidates of the task (`agent_hub.scheduler.load.inputs`, judged for the task's
  model and program, and for the subagent setting as `agent_hub.operations.placement.device_for` judges a child): the
  first eligible device, the least strained first (`agent_hub.scheduler.core.room_key`, ADR-1284), with room for a
  child (`agent_hub.operations.placement.room`) that announced `subagent.retry` (`following`: an older runner refuses
  the attempt's fields).
  The order is the one of a child's first placement (`agent_hub.operations.placement.order`, rule E-92), so a child
  and its attempt are ordered alike whether the parent shares a device with them or not.
  The refusing device is no candidate until its next heartbeat (`Candidate.refused`, `agent_hub.scheduler.load`), as
  for a main session's attempt. The parent's device is a candidate like every other one (ADR-2928, gap V5 (a) of
  ADR-1774) as soon as its runner announced `subagent.beside`, with which it starts a child the hub placed there
  (`taking`); an older one refuses such a child (`subagent_not_requested`) and is left out. The
  request is the attempt's first instruction (ADR-631 section 7, `hub.child_prompt`, moved from the child before it,
  which never worked). With
  no such device the attempt waits without a device; `agent_hub.scheduler.reschedule` places it later by the same
  filter (`fitting`). The parent's device completed the `subagent.request` when the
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
`stopped` with `REASON`, before the parent's runner drops the request's parameters. It too goes to its parent's
device only when that one announced `subagent.beside` (above).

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

**Why a child waits** is kept in its own `state_reason` while it is `requested` without a device (ADR-2928): the
scheduler's typed reason of the last judgment (`waits_for`), set at its creation (`start`,
`agent_hub.operations.children.create_child`) and by every pass that judged it, and none while no pass has judged it
(`agent_hub.scheduler.reschedule`). Its parent's device names it (`agent_hub.operations.remote.listing`), so a child
whose turn was only put off is never shown as one no device had room for.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import choice, combinations, review2_fallback, review_child
from agent_hub.agents.combinations import RUNTIME_FEATURES, Combination
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import (
    CAPACITY_MOVE,
    MODEL_ACCESS_ORDER,
    SUBAGENT_BESIDE,
    SUBAGENT_RETRY,
    SUBAGENT_RETRY_REASONS,
    announced,
    other_announced,
    outdated_devices,
)
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT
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
SHUTDOWN = "device_shutdown"
"""The end of a start that a restart of its device's runner cut off (`agent_runner.subagents.controller`): the child
was in a start state without a start task when the daemon came back, so nothing of it ran."""
ENDING = ("stopping", "stopped", "failed")
RECONCILE_HINT = "reconcile"
"""The hint that makes the parent's device read its device state now (`agent_hub.operations.remote.RECONCILE_HINT`;
not imported: that module imports the transitions, which import this one)."""


@dataclass(frozen=True)
class Reviewer:
    """A child whose attempt goes only where its access opens - a review child of a preferred Review 2 model or of the
    base's one beside a task of the second program (ADR-1882), with its own combination or on its task's (`keeps`), or a
    subagent the hub chose the other program for -: what decides whether its attempt has an access and which device
    feature that needs (`usable`)."""

    program: str
    kind: str
    """The access kind of its combination: only a subscription may need a device feature (`needed`)."""
    model: str | None
    """The preferred Review 2 model; None for a subagent whose program the hub chose (`choice.for_child`), whose attempt
    keeps its combination and falls back to no other model (`usable`)."""
    org: UUID
    owner: UUID
    wg: UUID
    task: UUID
    """Its task, whose consent is one of the crossing rules of its access (`review_child._access`)."""
    keeps: bool = False
    """It runs its task's own combination (`review_child.Kept`): nothing is stored for it, so only the access kind of
    the task counts for it."""
    review: bool = False
    """It has the rights profile `review`: without a model it is a Review 1 on the implementer's program, whose attempt
    never runs another one (`agent_hub.agents.implementer`, `_ends`)."""


REVIEWED = (
    "sc.agent_program, sc.access_kind, sc.model_id, tc.agent_program, tc.access_kind, c.requested_model,"
    " c.agent_profile->>'name', c.org_id, c.owner_id, c.wg_id, c.task_id"
)
"""What `_reviewer` reads of a child `c`: its own combination, its task's, the model and the rights profile it was
requested with, and whose it is."""
COMBINED = (
    " LEFT JOIN hub.session_combination sc ON sc.session_id = c.id"
    " LEFT JOIN hub.task_combination tc ON tc.task_id = c.task_id"
)
"""The combinations of `REVIEWED`: two probes of primary keys."""


def _reviewer(row: Sequence[Any]) -> Reviewer | None:
    """The `Reviewer` of a child by its row `REVIEWED`: one with its own combination, or a reviewer of the preferred
    Review 2 model whose task runs that model's program itself (`review_child.Kept`); None for every other child."""
    program, kind, model, pinned, pinned_kind, requested, profile, *whose = row
    keeps = program is None and _keeps(pinned, requested, profile)
    if program is None and not keeps:
        return None
    if keeps:
        program, kind, model = pinned, pinned_kind, requested
    named = None if model is None else str(model)
    org, owner, wg, task = (UUID(str(item)) for item in whose)
    review = profile == review_child.PROFILE
    return Reviewer(str(program), str(kind), named, org=org, owner=owner, wg=wg, task=task, keeps=keeps, review=review)


def _keeps(pinned: Any, requested: Any, profile: Any) -> bool:
    """The child is a reviewer whose requested model is the preferred Review 2 model of a base and runs on the program
    `pinned` of its task, while the feature `multi_agent` holds that pin."""
    known = settings.access()
    if pinned is None or requested is None or profile != review_child.PROFILE or known is None:
        return False
    return known.features.enabled(MULTI_AGENT) and review_child.preferred_program(str(requested)) == pinned


def _runtime(reviewer: Reviewer | None, program: Any) -> str | None:
    """The device feature of the program of the child's own combination (`program`, None without one) or of its task's
    for a reviewer that keeps that."""
    if program is None and reviewer is not None:
        program = reviewer.program
    return None if program is None else RUNTIME_FEATURES.get(program)


def usable(connection: Connection, reviewer: Reviewer | None, now: datetime) -> tuple[Combination | None, str | None]:
    """The combination the child's attempt can run on now, or None with the reason why there is none
    (`review_child.usable`); `(None, None)` for every other child, without a statement. A subagent whose program the
    hub chose keeps its combination: only the device feature its access kind needs is read again
    (`Combination.needs`) - the devices that open its access are `opening`'s to name -, and without a usable access it
    waits on that program like every session whose access is used up. A reviewer of the first program on an API key
    (`review_child.on_first`) keeps its stored combination: `review_child.usable` names a subscription alone for it,
    also while none is usable."""
    if reviewer is None:
        return None, None
    known = settings.access()
    found, reason = review_child.usable(
        connection,
        reviewer.program,
        task=reviewer.task,
        owner=reviewer.owner,
        org=reviewer.org,
        model=reviewer.model,
        now=now,
        admin_on=known is not None and known.features.enabled(ADMIN_PRIVATE_ACCESSES),
        only=reviewer.kind if reviewer.keeps else None,
        wg=reviewer.wg,
        stored=reviewer.kind,
    )
    if reviewer.model is None:
        return (replace(found, devices=None) if found is not None and found.kind == reviewer.kind else None), None
    return found, reason


def needed(connection: Connection, reviewer: Reviewer | None, now: datetime) -> Combination | None:
    """The combination of a waiting attempt whose access names what its device needs now besides its program's runtime,
    for the sweep: a feature (`Combination.needs`: `model.program_records` while only a further subscription of the
    organization is usable) and the devices that open it (`Combination.devices`), read anew in every pass: no device
    while a usable one has none that takes it (`no_device`), so the attempt waits instead of starting where its access
    is refused. None
    for every other child, for one on an API key, which needs no record of the organization, without a statement, and
    for one no combination of which is usable any more: it goes to a device of its program, whose access decision then
    judges it, as that of every session whose access ends while it waits."""
    if reviewer is None or reviewer.kind != combinations.SUBSCRIPTION:
        return None
    found, reason = usable(connection, reviewer, now)
    if found is None and reason == review2_fallback.NO_DEVICE:
        family = review_child.FAMILY_OF[reviewer.program]
        kept = combinations.find(reviewer.program, family, combinations.SUBSCRIPTION)
        assert kept is not None  # `usable` judged it
        return replace(kept, devices=frozenset())
    return found


def _able(connection: Connection, reviewer: Reviewer, among: Collection[str], now: datetime) -> frozenset[str]:
    """`choice.again` for the attempt of a subagent the hub chose the program for."""
    known = settings.access()
    assert known is not None  # the hub chose its program by them
    asked = choice.Asked(
        user=reviewer.owner,
        org=reviewer.org,
        wg=reviewer.wg,
        root_key=known.root_key,
        now=now,
        admin_on=known.features.enabled(ADMIN_PRIVATE_ACCESSES),
        kind=reviewer.kind,
    )
    return choice.again(connection, asked, reviewer.program, among)


def opening(
    connection: Connection, reviewer: Reviewer | None, found: list[Candidate], now: datetime
) -> list[Candidate]:
    """Those of the candidates `found`, which have room for the attempt, that can use the access of its program which
    wins among them, for a subagent the hub chose the program for (module docstring); `found` for every other child,
    without a statement: those of a review child open its access already (`_running`)."""
    if reviewer is None or reviewer.model is not None or not found:
        return found
    able = _able(connection, reviewer, [item.device_id for item in found], now)
    return [item for item in found if item.device_id in able]


def _placeable(
    connection: Connection, reviewer: Reviewer | None, found: list[Candidate], parent_device: str, now: datetime
) -> list[Candidate]:
    """`opening` for an attempt that waits already: `found` once no device could ever start it (module docstring)."""
    able = opening(connection, reviewer, found, now)
    if able or reviewer is None or not found or _ever(connection, reviewer, parent_device, now):
        return able
    return found


TAKES_SQL = (
    "SELECT a.device_id::text FROM hub.wg_device a JOIN hub.device d ON d.id = a.device_id"
    " WHERE a.wg_id = %(wg)s AND a.unassigned_seq IS NULL AND d.state = 'active' AND %(retry)s = ANY(d.features)"
    " AND (a.device_id <> %(parent)s OR %(beside)s = ANY(d.features))"
)
"""The devices of a workgroup whose runner takes an attempt (`taking`), online or not: one statement over the
workgroup's own devices, as `agent_hub.device.features.other_announced`."""


def _ever(connection: Connection, reviewer: Reviewer, parent_device: str, now: datetime) -> bool:
    """Whether a device of the workgroup, online or not, with room or not, could ever start the attempt of a subagent
    the hub chose the program for: of the devices that take an attempt (`TAKES_SQL`) one uses the access that wins
    among them. An access only another device opens takes no part: it would never serve the attempt (ADR-1027 section
    5)."""
    values = {"wg": reviewer.wg, "retry": SUBAGENT_RETRY, "parent": parent_device, "beside": SUBAGENT_BESIDE}
    takes = [str(row[0]) for row in connection.execute(TAKES_SQL, values).fetchall()]
    return bool(takes) and bool(_able(connection, reviewer, takes, now))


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
    """The device feature of that own program, or of its task's for a reviewer that keeps that: the attempt goes only to
    a device that announced it (`device_for`, `candidates`); None for every other child, which runs its task's
    program."""
    reviewer: Reviewer | None = None
    """The review child whose access was judged again (`usable`); None for every other child."""
    access: Combination | None = None
    """The combination its attempt can run on now, as a request would get it: a subscription, or the owner's API key
    once every one is used up; its `needs` is the device feature it needs besides `runtime`, its `devices` those that
    open it."""
    avoid: str | None = None
    """The device that refused the child, never gave it a VM (`agent_hub.failover.watchdog`) or cut its start off by
    a restart of its runner: the attempt goes to another one while one has room (ADR-2928)."""
    unusable: str | None = None
    """Why no combination is usable now (`quota`, `credential`, `no_device`): the attempt falls back with this
    reason (`start`)."""
    reason: str = REASON
    """Why the child before it ended, the reason of the attempt's first transition: the refusal, `stalled`, or
    `device_shutdown` (`SHUTDOWN`)."""

    @property
    def keeps(self) -> bool:
        """The attempt is a reviewer on its task's own combination (`Reviewer.keeps`)."""
        return self.reviewer is not None and self.reviewer.keeps


def planned(
    connection: Connection, task: TaskRow, session_id: UUID, now: datetime, *, reason: str = REASON
) -> Plan | None:
    """The next attempt after the start of the child `session_id` of the locked task ended with `reason` - its device
    refused it, the hub ended a start that did not come up, or a restart of its device's runner cut the start off
    (`SHUTDOWN`) -, None when that ends the child (module docstring). Runs before the end is stored."""
    if task.state == "closed":
        return None
    # a main session has no parent: no row (the parent of a child requested it, so it runs on a device)
    row = connection.execute(
        "SELECT c.first_working_at IS NULL, COALESCE(c.retry_of, c.id), p.device_id, p.state,"
        f" c.subagent_setting_model IS NOT NULL, c.device_id::text, {REVIEWED}"
        f" FROM hub.session c JOIN hub.session p ON p.id = c.parent_session_id{COMBINED} WHERE c.id = %s",
        (session_id,),
    ).fetchone()
    if row is None:
        return None
    fresh, first, parent_device, parent_state, setting, device, program, *_ = row
    if not fresh or parent_state in ENDING:
        return None
    if not announced(connection, parent_device, SUBAGENT_RETRY):
        return None  # an older runner does not follow the chain: the refusal ends the child as before
    if reason == SHUTDOWN and not announced(connection, parent_device, SUBAGENT_RETRY_REASONS):
        return None  # an older runner pinged the parent with this end already: it stays the child's end
    if not other_device(connection, task.wg_id, parent_device):
        return None  # no other device could ever take it: the child ends with its reason (Review 2 of #1310)
    attempts = cast(
        tuple[int],
        connection.execute(
            "SELECT count(*) FROM hub.session WHERE id = %s OR retry_of = %s", (first, first)
        ).fetchone(),
    )[0]
    reviewer = _reviewer(row[6:])
    found, unusable = usable(connection, reviewer, now)
    plan = Plan(
        refused=session_id,
        first=UUID(str(first)),
        parent_device=UUID(str(parent_device)),
        setting=bool(setting),
        held=attempts >= settings.capacity_refusals(),
        combined=program is not None,
        runtime=_runtime(reviewer, program),
        reviewer=reviewer,
        access=found,
        unusable=unusable,
        avoid=device,
        reason=reason,
    )
    return None if _ends(connection, task, plan, now) else plan


def _ends(connection: Connection, task: TaskRow, plan: Plan, now: datetime) -> bool:
    """Whether the attempt of a reviewer on its task's combination could only fall back to the first program
    (`_kept_fallback`) in a test workgroup, where no session of another program than the task's starts
    (`placement.one_vm`): it ends instead, and the parent's next request is judged anew. So does the attempt of a
    Review 1 on the implementer's program that no device could ever start: it would be an ordinary child on the task's
    program, which the implementer does not run (KONZEPT E-104)."""
    if plan.reviewer is not None and plan.reviewer.review and plan.reviewer.model is None:
        return not startable(connection, task, plan, now)
    if not plan.keeps or not placement.one_vm(connection, task):
        return False
    return plan.unusable is not None or not startable(connection, task, plan, now)


def other_device(connection: Connection, wg_id: UUID, parent_device: UUID) -> bool:
    """Whether an attempt could ever be placed (module docstring): another active device assigned to the workgroup
    that announced `subagent.retry` (`agent_hub.device.features.other_announced`), or the parent's own device when it
    starts a child the hub placed there (`subagent.beside`) - online or not, with room or not: the sweep places the
    attempt once it can. With none the attempt would wait for good while its parent is told a retry follows, so no
    attempt is made."""
    return other_announced(connection, wg_id, parent_device, SUBAGENT_RETRY) or announced(
        connection, parent_device, SUBAGENT_BESIDE
    )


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
            child=True,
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
    access: Combination | None = None,
    avoid: str | None = None,
    read: list[Candidate] | None = None,
) -> UUID | None:
    """The device of a child's attempt (module docstring): the first eligible candidate with room for a child that
    takes one placed later (`taking`) - for a child that took the subagent setting (`setting`) only one that announced
    `model.access_order`, as `agent_hub.operations.placement.device_for`, and for a child of its own program
    (`runtime`, a review child of ADR-1882) only one that announced that program's runtime and that opens its `access`
    (`Plan.access`: its `needs` and `devices`), as the child's own placement; `avoid` (`Plan.avoid`) only when no other
    one has room. `read`: the candidates the caller read already in this transaction for the same `now` (`of_task`);
    absent: read here. Their occupancy and disk reservations are read here in either case, after the placement lock
    (`load.refreshed`). None: none now, the attempt waits."""
    found = _decided(
        connection,
        task,
        parent_device,
        now,
        setting=setting,
        runtime=runtime,
        access=access,
        avoid=avoid,
        read=of_task(connection, task, now) if read is None else read,
    )
    return found if isinstance(found, UUID) else None


def _running(
    connection: Connection, found: list[Candidate], *, runtime: str | None, access: Combination | None
) -> list[Candidate]:
    """Those of `found` that run the child's own program and open its access (`device_for`, `Combination.needs` and
    `Combination.devices`): a child of its own program goes only to the devices that run it (ADR-1882)."""
    running = load.with_runtime(connection, found, runtime)
    if access is None:
        return running
    return load.among(load.with_runtime(connection, running, access.needs), access.devices)


def _decided(
    connection: Connection,
    task: TaskRow,
    parent_device: UUID,
    now: datetime,
    *,
    setting: bool,
    runtime: str | None,
    access: Combination | None,
    avoid: str | None,
    read: list[Candidate],
    reviewer: Reviewer | None = None,
) -> UUID | str:
    """`device_for` among the candidates `read` (`of_task`), or the scheduler's reason why the attempt waits
    (`waits_for`). `reviewer`: the attempt keeps that combination of its own (`opening`)."""
    # the one order of a child's candidates (`placement.order`, rule E-92): the least strained first (`room_key`,
    # ADR-1284), the scheduler's order among equals - the smallest occupancy of now once it takes the child, the lowest
    # load score, the turn of the round (ADR-1452; the caller holds the task row)
    current = load.refreshed(connection, _running(connection, read, runtime=runtime, access=access))
    own = str(parent_device)
    usable = fitting(connection, placement.order(current, now), own, now, setting=setting)
    usable = opening(connection, reviewer, usable, now)
    if not usable:
        return waits_for(connection, task.wg_id, current, own, now, setting=setting)
    return UUID(next((item for item in usable if item.device_id != avoid), usable[0]).device_id)


def elsewhere(connection: Connection, task: TaskRow, plan: Plan, now: datetime) -> bool:
    """Whether a device other than the one the child is on (`Plan.avoid`) has room for its attempt now: the filter of
    `device_for` over candidates read without the placement lock, so it only says whether ending the child's start is
    worth it (`agent_hub.failover.watchdog`); the attempt is then placed by `device_for`. A held attempt starts nowhere
    now."""
    if plan.held:
        return False
    read = of_task(connection, task, now, own=plan.combined)
    running = _running(connection, read, runtime=plan.runtime, access=plan.access)
    # their occupancy and disk reservations, which `of_task` leaves out, without the placement lock
    found = placement.order(load.refreshed(connection, running, locked=False), now)
    usable = fitting(connection, found, str(plan.parent_device), now, setting=plan.setting)
    usable = opening(connection, plan.reviewer, usable, now)
    return any(item.device_id != plan.avoid for item in usable)


def waits_for(
    connection: Connection,
    wg_id: UUID,
    found: list[Candidate],
    parent_device: str,
    now: datetime,
    *,
    setting: bool,
    attempt: bool = True,
) -> str:
    """Why a child without a device waits, in the scheduler's typed reasons (03-api.md section 4.6.2), for its
    candidates `found` of which none fits (`fitting`): as its registration names it
    (`agent_hub.operations.placement.waiting_reason`), and without any candidate the reason of the workgroup
    (`load.without_device`)."""
    if not found:
        return load.without_device(connection, wg_id).reason
    eligible = placement.order(found, now)
    able = taking(connection, eligible, parent_device, setting=setting, attempt=attempt)
    return placement.waiting_reason(found, eligible, able, now)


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
    announced `capacity.move` (it takes a remote child; the field `retry_of` is not sent for it); the parent's device
    like every other one once it announced `subagent.beside` (`taking`); room for a
    child (`agent_hub.operations.placement.with_room`) and - for a child that took the subagent setting (`setting`) -
    announced `model.access_order` (`agent_hub.operations.placement.outdated_for_setting`). Each condition is read for
    all candidates at once (`following`, `placement.with_room`), so its statements do not grow with the number of
    candidates (ADR-1191)."""
    able = taking(connection, candidates, parent_device, setting=setting, attempt=attempt)
    return placement.with_room(connection, able, now)


def taking(
    connection: Connection, candidates: list[Candidate], parent_device: str, *, setting: bool, attempt: bool = True
) -> list[Candidate]:
    """The candidates whose runner takes a child placed after its registration (`fitting` without the room), in their
    order. Protocol only: where the parent runs orders nothing and leaves nothing out (ADR-2928); its runner starts a
    child it did not request in that moment only since `subagent.beside`, read only while its device is a candidate."""
    able = following(connection, candidates, SUBAGENT_RETRY if attempt else CAPACITY_MOVE)
    own = [item for item in able if item.device_id == parent_device]
    if own and not following(connection, own, SUBAGENT_BESIDE):
        able = [item for item in able if item.device_id != parent_device]
    return following(connection, able, MODEL_ACCESS_ORDER) if setting else able


def following(connection: Connection, candidates: list[Candidate], feature: str) -> list[Candidate]:
    """The candidates that announced `feature`, in their order, in one statement: `subagent.retry` for an attempt (an
    older runner would refuse the field `retry_of` of the attempt in its device state and the parent's instructions
    that name the first child), `capacity.move` for a first child that waits since its registration (it takes a remote
    child, ADR-1284 decision 6), `subagent.beside` for the parent's own device, `model.access_order` for a child that
    took the subagent setting (`taking`)."""
    outdated = set(outdated_devices(connection, [item.device_id for item in candidates], feature))
    return [item for item in candidates if item.device_id not in outdated]


def _fallback(
    connection: Connection, plan: Plan, now: datetime, reason: str = review2_fallback.NO_DEVICE
) -> review2_fallback.Fallback | None:
    """The fallback of a refused review child of the second program (ADR-1882 amendment of 2026-12-23) with its
    `reason` - no access of it is usable now (`Plan.unusable`), or no device could ever start its attempt
    (`no_device`, `startable`): its preferred model's base model, None for a model that is no preferred Review 2
    model. One that runs its task's combination gets one of the first program with it, as its request would
    (`review_child.on_first`)."""
    if plan.reviewer is not None and plan.reviewer.keeps:
        return _kept_fallback(connection, plan.reviewer, now, reason)
    row = connection.execute(
        "SELECT model_id FROM hub.session_combination WHERE session_id = %s", (plan.refused,)
    ).fetchone()
    found = None if row is None or row[0] is None else review_child.preferred_of(str(row[0]))
    if row is None or found is None:
        return None
    program, base_model = found
    return review2_fallback.Fallback(model=base_model, preferred=str(row[0]), program=program, reason=reason)


def _kept_fallback(connection: Connection, reviewer: Reviewer, now: datetime, reason: str) -> review2_fallback.Fallback:
    """`_fallback` of a reviewer that runs its task's combination (`Reviewer.keeps`)."""
    known, preferred = settings.access(), str(reviewer.model)
    program, base_model = cast(tuple[str, str], review_child.preferred_of(preferred))
    held = combinations.find(program, review_child.FAMILY_OF[program], reviewer.kind)
    assert held is not None  # the task is pinned to it
    own = review_child.on_first(
        connection,
        held,
        task=reviewer.task,
        owner=reviewer.owner,
        org=reviewer.org,
        wg=reviewer.wg,
        model=base_model,
        now=now,
        admin_on=known is not None and known.features.enabled(ADMIN_PRIVATE_ACCESSES),
    )
    return review2_fallback.Fallback(
        model=base_model, preferred=preferred, program=program, reason=reason, combination=own
    )


def startable(connection: Connection, task: TaskRow, plan: Plan, now: datetime) -> bool:
    """Whether a device of the workgroup could ever start the attempt of a child with its own combination: another one
    that announced `subagent.retry`, the runtime of the child's own program and what its access needs
    (`Plan.access`), is one of those that open it, and that the scheduler's conditions that do not depend on the moment
    let through (`agent_hub.scheduler.load.other_structural`) - closed for new sessions, offline or full now or not, as
    `agent_hub.operations.placement.other_mover` asks it for a first child -, or the parent's own one by the same
    features once it takes a child placed later (`agent_hub.operations.placement.waits_beside`, ADR-2928): its entry of
    the device state names the program. For a subagent whose program the hub chose a device that also opens an access of
    that program (`_ever`), the parent's own one included in the same way. A reviewer on its task's program
    (`Plan.keeps`) is judged by the same question, with that program's runtime and the devices that open its access."""
    if plan.reviewer is not None and plan.reviewer.model is None:
        return _ever(connection, plan.reviewer, str(plan.parent_device), now)
    needs, devices = (None, None) if plan.access is None else (plan.access.needs, plan.access.devices)
    asked = [item for item in (SUBAGENT_RETRY, plan.runtime, needs) if item is not None]
    if load.other_structural(connection, task.wg_id, plan.parent_device, asked, devices):
        return True
    # the parent's device announced `subagent.retry`: without it there is no attempt (`planned`)
    return placement.waits_beside(connection, plan.parent_device, runtime=plan.runtime, needs=needs, devices=devices)


def _operation_of(connection: Connection, session: UUID) -> UUID | None:
    """The `subagent.request` the refused child was created for."""
    row = connection.execute("SELECT origin_operation_id FROM hub.session WHERE id = %s", (session,)).fetchone()
    return None if row is None or row[0] is None else UUID(str(row[0]))


def start(connection: Connection, task: TaskRow, plan: Plan, now: datetime, effects: Effects) -> UUID:
    """Create and place the next attempt of the refused child (after the refusal is stored, so the scheduler sees it);
    its ID. The caller holds the task row."""
    child = UUID(uuid7(int(now.timestamp() * 1000)))
    # ADR-1882 amendments of 2026-12-23 and 2026-12-26: a review child of the second program that has no usable access
    # now, or that no device could ever start, falls back - its attempt is an ordinary child of the task on the
    # base's `review2_model`; while its devices are only closed for new sessions, offline or full, or while it is held,
    # it keeps its own combination and waits as any attempt
    fallback = None if plan.unusable is None else _fallback(connection, plan, now, plan.unusable)
    ordinary = False
    # read once for the attempt and its fallback, which chooses again from the same candidates (a held attempt chooses
    # no device)
    read = [] if plan.held else of_task(connection, task, now, own=plan.combined)
    # a held attempt waits for its hold, which only a chain of refusals calls want of capacity
    found: UUID | str | None = REASON if plan.held and plan.reason == REASON else None
    if fallback is None and not plan.held:
        found = _decided(
            connection,
            task,
            plan.parent_device,
            now,
            setting=plan.setting,
            runtime=plan.runtime,
            access=plan.access,
            avoid=plan.avoid,
            read=read,
            reviewer=plan.reviewer,
        )
    waiting_on = not isinstance(found, UUID)
    judged = plan.combined or plan.keeps
    if fallback is None and judged and waiting_on and not startable(connection, task, plan, now):
        fallback = _fallback(connection, plan, now)
        # a subagent the hub chose its program for: an ordinary child of its task, whose program some device may run;
        # never a Review 1, which keeps its implementer's program (KONZEPT E-104) and waits
        ordinary = plan.reviewer is not None and plan.reviewer.model is None and not plan.reviewer.review
    # the first program beside a task of another one (`_kept_fallback`): its own combination, stored with the attempt
    first = None if fallback is None else fallback.combination
    if (fallback is not None or ordinary) and not plan.held:
        # on the task's program, which the candidates of a child with its own combination were not asked for, or on the
        # first one, which the candidates of a child of its task's program were not read for
        found = _decided(
            connection,
            task,
            plan.parent_device,
            now,
            setting=plan.setting,
            runtime=load.runtime_of(connection, task.id) if first is None else first.runtime_feature,
            access=first,
            avoid=plan.avoid,
            read=read if first is None else of_task(connection, task, now, own=True),
        )
    device = found if isinstance(found, UUID) else None
    waits = None if isinstance(found, UUID) else found
    hold = now + timedelta(seconds=settings.refusal_hold_seconds()) if plan.held else None
    joins = None
    if device is not None:
        # the running session VM of its workgroup and program the attempt joins there (ADR-3028): the refused child's
        # program, or its task's for a fallback and for an ordinary child of the task
        own = plan.refused if fallback is None and not ordinary else None
        program = sessionvms.program_of(connection, task.id, own) if first is None else first.program
        joins = sessionvms.join(connection, task.wg_id, device, program, now)
    connection.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, vm_id, parent_session_id,"
        " origin_operation_id, depth, state, agent_kind, created_at, triggered_by, github_identity, agent_profile,"
        " requested_model, requested_by_role, subagent_setting_model, retry_of, not_before, placed_at, join_vm_id,"
        " state_reason)"
        " SELECT %s, task_id, org_id, wg_id, owner_id, %s, NULL, parent_session_id, origin_operation_id, depth,"
        " 'requested', agent_kind, %s, triggered_by, github_identity, agent_profile, COALESCE(%s, requested_model),"
        " requested_by_role, subagent_setting_model, %s, %s, %s, %s, %s FROM hub.session WHERE id = %s",
        (
            child,
            device,
            now,
            None if fallback is None else fallback.model,
            plan.first,
            hold,
            None if device is None else now,
            joins,
            waits,
            plan.refused,
        ),
    )
    if fallback is not None:
        review2_fallback.record(connection, task.id, fallback, now, _operation_of(connection, plan.refused))
        if first is not None:
            review_child.pin(connection, child, first, fallback.model, now)
    elif ordinary:
        LOG.info("child_retry.task_program session=%s first=%s", child, plan.first)
    elif plan.reviewer is not None and plan.access is not None and not plan.keeps:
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
        (child, plan.reason, now, now),
    )
    audit(
        connection,
        HUB,
        "session.requested",
        task,
        now,
        detail={"reason": plan.reason, "model_access": None, "model_id": None},
        session_id=child,
        device_id=plan.parent_device,
        target=("session", child),
    )
    # the request is the attempt's first instruction (ADR-631 section 7; every child has the `subagent.request` it was
    # created for); the child before it never worked (`planned`), so nothing of the request was carried out: its row
    # moves to the attempt open again, also when its device had taken it before the start stalled (no row is deleted,
    # E-66)
    connection.execute(
        "INSERT INTO hub.child_prompt (operation_id, session_id, routed_at)"
        " SELECT origin_operation_id, id, %s FROM hub.session WHERE id = %s"
        " ON CONFLICT (operation_id) DO UPDATE SET session_id = EXCLUDED.session_id, routed_at = EXCLUDED.routed_at,"
        " accepted_at = NULL WHERE hub.child_prompt.refusal IS NULL",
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
    """The device of a waiting child attempt's parent (`agent_hub.scheduler.reschedule`; the parent requested it, so it
    has one): the candidate that needs `subagent.beside` (`taking`) and the device told of its placement; None for a
    session that is no child attempt. The statement of `develop`,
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
    `child_anywhere` is off, by the same filter as at its creation (`fitting`: announced `subagent.retry`, its parent's
    device with `subagent.beside`, room for a child, the subagent setting; and for a review child of its own program
    the devices that announced that program's runtime and what its access needs, as `device_for`, and for a subagent the
    hub chose the program for those that open its access, `opening`); None for a session that is no child
    attempt. While the switch is on, the sweep reads `waiting` and takes `waiting_candidates` instead."""
    parent = parent_device(connection, session_id)
    if parent is None:
        return None
    setting, *row = cast(
        tuple[Any, ...],
        connection.execute(
            f"SELECT c.subagent_setting_model IS NOT NULL, {REVIEWED} FROM hub.session c{COMBINED} WHERE c.id = %s",
            (session_id,),
        ).fetchone(),
    )
    reviewer = _reviewer(row)
    running = _running(connection, found, runtime=_runtime(reviewer, row[0]), access=needed(connection, reviewer, now))
    fit = fitting(connection, running, parent, now, setting=bool(setting))
    return _placeable(connection, reviewer, fit, parent, now)


WAITING_SQL = (
    "SELECT p.device_id::text, c.retry_of IS NOT NULL, c.subagent_setting_model IS NOT NULL,"
    f" o.state IN ('accepted', 'executing'), c.created_at, {REVIEWED} FROM hub.session c"
    " JOIN hub.session p ON p.id = c.parent_session_id JOIN hub.operation o ON o.id = c.origin_operation_id"
    f"{COMBINED} WHERE c.id = %s"
)
"""A child's parent's device, whether it is an attempt, whether it took the subagent setting, whether its
`subagent.request` still lives, its creation (`Waiting.overdue`) and what makes it a reviewer (`REVIEWED`) - one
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
    reviewer = _reviewer(row[5:])
    runtime = _runtime(reviewer, row[5])
    return Waiting(str(row[0]), bool(row[1]), bool(row[2]), bool(row[3]), runtime, row[4], reviewer)


def waiting_candidates(
    connection: Connection, child: Waiting, found: list[Candidate], now: datetime
) -> list[Candidate]:
    """The candidates of a waiting child that is not orphaned (`agent_hub.scheduler.reschedule`, while the hub switch
    `child_anywhere` is on) - an attempt after a refusal, or a first child that waits since its registration
    (`agent_hub.operations.placement.Waits`) - by the same filter as at its creation (`fitting`), and for a review
    child of its own program only the devices that announced that program's runtime and what its access needs, as
    `device_for` (ADR-1882); for a subagent the hub chose the program for those that open its access (`opening`)."""
    own = _own(connection, child, found, now)
    fit = fitting(connection, own, child.parent_device, now, setting=child.setting, attempt=child.attempt)
    return _placeable(connection, child.reviewer, fit, child.parent_device, now)


def _own(connection: Connection, child: Waiting, found: list[Candidate], now: datetime) -> list[Candidate]:
    return _running(connection, found, runtime=child.runtime, access=needed(connection, child.reviewer, now))


def unplaced(connection: Connection, wg_id: UUID, child: Waiting, found: list[Candidate], now: datetime) -> str:
    """Why the waiting child stays without a device while no candidate of `found` fits it (`waits_for`)."""
    own = _own(connection, child, found, now)
    return waits_for(connection, wg_id, own, child.parent_device, now, setting=child.setting, attempt=child.attempt)


KEEP_REASON_SQL = (
    "UPDATE hub.session SET state_reason = %s WHERE id = %s AND state = 'requested' AND device_id IS NULL"
    " AND state_reason IS DISTINCT FROM %s"
)
"""The waiting reason of one child (`keep_reason`), by the primary key of `hub.session`."""
UNJUDGED_SQL = (
    "SELECT org_id FROM hub.session WHERE id = %s AND parent_session_id IS NOT NULL AND state = 'requested'"
    " AND device_id IS NULL AND state_reason IS NOT NULL FOR NO KEY UPDATE SKIP LOCKED"
)
"""The waiting child whose reason a pass that could not judge it takes back (`unjudged`), by the primary key of
`hub.session`; none while another transaction holds its row."""


def keep_reason(
    connection: Connection,
    session_id: UUID,
    reason: str | None,
    *,
    org_id: UUID,
    parent: str | None,
    effects: Effects,
) -> bool:
    """Keep why the waiting child whose row the caller holds waits (module docstring); whether that changed. Only a
    change is written and told: the browsers with the session's row, the parent's device (`parent`, None where the
    caller did not read it) with `reconcile`."""
    changed = connection.execute(KEEP_REASON_SQL, (reason, session_id, reason)).rowcount > 0
    if changed:
        effects.org_frame(org_id, "session", rows.session_frame(connection, session_id))
        if parent is not None:
            effects.hint(UUID(parent), RECONCILE_HINT, {})
    return changed


def unjudged(connection: Connection, session_id: UUID, effects: Effects) -> bool:
    """A pass left the waiting child unjudged (another transaction held a lock): the reason of an earlier judgment is
    no longer known to be true, so it names none until the next judgment. No lock is waited for and the audit lock is
    not needed; a session that is no waiting child is left as it is."""
    row = connection.execute(UNJUDGED_SQL, (session_id,)).fetchone()
    if row is None:
        return False
    return keep_reason(connection, session_id, None, org_id=UUID(str(row[0])), parent=None, effects=effects)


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
    # why it waited (`state_reason`) ends with the wait
    connection.execute(
        "UPDATE hub.session SET device_id = %s, placed_at = %s, join_vm_id = %s, state_reason = NULL WHERE id = %s",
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
    "SELECT s.state, s.device_id, EXISTS (SELECT 1 FROM hub.session_access a WHERE a.session_id = s.id),"
    " p.device_id FROM hub.session s JOIN hub.session p ON p.id = s.parent_session_id WHERE s.id = %s"
)
"""The state and device of a placed child, whether the hub has decided its access, and its parent's device (`begin`)."""
CLOSE_SQL = (
    "UPDATE hub.access_pending SET decided_at = %s"
    " WHERE occasion = 'session' AND subject = %s AND trigger = 'child' AND decided_at IS NULL"
)
"""Close the row that held a child's start (`begin`), by the primary key."""


class Undecided(Exception):
    """The hub could make no access decision for a placed child: its start stays missing (`begin`)."""


def begin(connection: Connection, session_id: UUID, now: datetime, effects: Effects) -> bool:
    """Start a placed child whose start is missing (`agent_hub.sessions.first_start`): the hub decides its model access
    and announces it (`_announce`); whether it did. The task row is locked first, after the global audit lock
    (`lock_task`), as every writer of the task's sessions does, so what is read here holds until the commit: of two
    callers the second finds the order and no open row and changes nothing, so a child gets one decision and one
    start order. A row of `hub.access_pending` that held the start is closed in the same transaction: until it commits
    the state of the child's device leaves the child out (`agent_hub.device.state.LIVE_SQL`), and `Undecided` keeps it
    open, so no device starts a child without its order. A child that is stopped or ended meanwhile gets no decision:
    nothing starts it. An order another decision recorded meanwhile (its device connected anew, `access.adopt`)
    stays, and only the announcement follows. The parent's device reads its state again: until now it may have listed
    the child with the reason `access_pending` (`agent_hub.operations.remote.listing`)."""
    [(task_id,)] = connection.execute("SELECT task_id FROM hub.session WHERE id = %s", (session_id,)).fetchall()
    task = cast(TaskRow, lock_task(connection, task_id))
    [(state, device, decided, parent)] = connection.execute(BEGIN_SQL, (session_id,)).fetchall()
    held = connection.execute(CLOSE_SQL, (now, str(session_id))).rowcount > 0
    if state != "requested" or device is None or (decided and not held):
        return False
    decides = not decided
    if decides and access.decide_placed(connection, session_id, now, trigger=access.CHILD, effects=effects) is None:
        raise Undecided
    if parent is not None:
        effects.hint(parent, RECONCILE_HINT, {})
    _announce(connection, task, session_id, UUID(str(device)), now=now, effects=effects)
    return True
