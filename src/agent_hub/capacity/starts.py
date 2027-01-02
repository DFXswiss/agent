"""Admission of session-owned work starts. The hub owns order, reservations and retries.

Waiting rows carry only a caller, never a destination. Polls renew a short lease. The
placement lock serializes grants with session placement and safe session releases.
Work requires a live local session. CI also accepts the assigned controller of a linked pull request.
When the target differs, the session release protocol must complete before that runner can execute anything.

Lock order (`dispatch`, `agent_hub.scheduler.occupancy`, "Lock order"): the caller is authenticated without a lock,
then the judgement takes the placement lock alone, without the global audit lock, while it holds no row, and only then
the task row, the session row and the ticket's row, each `SKIP LOCKED`. It changes no state the audit chain records
and appends no audit row (its history is `hub.work_start_history`), so it runs inside `audit.chain.without_audit_lock`:
an append there would raise and roll the judgement back, never lose a row. Every writer of the chain holds the audit
lock until its commit; a start that waited for it stood behind all of them (production 2026-12-26: the lock held in 95
to 99 of 100 samples, a median of 0.6 to 3.1 s per request).

No request judges a start, whether a lock is held or free (V23 of the hub call inventory, ADR-1191): a judgement reads
every device of the workgroup and took most of the 100 ms a request had then. A request that is to be judged answers
that its ticket waits, with `poll_after_ms`, takes no placement lock and only tries the rows, and the hub's worker
judges the ticket right after that answer (`agent_hub.capacity.later`): the same `dispatch` with `leave` false
(`judge_start`), in a transaction of the hub's own. While another transaction holds the lock or a row (`Held`), its
savepoint is rolled back and the worker tries again. A refusal that met its ticket's row held is kept with the grant it
gives back (`Request.refuses`, `later.left`), so no later poll renews that grant and no newer grant is ever given back
for it. Only a judgement gives a grant. A request opens its ticket by `opened`, which settles first polls that arrive at
once without waiting. Only a request opens a ticket, never the worker (`there`): a first poll that could not write its
row leaves no ticket, a `close` after it finds none and answers `closed`, and nothing may start then; without a `close`
the runner's next poll opens the ticket.

A `close` takes neither the lock nor a row of the task or the session: it only ends the caller's own ticket,
whose row it tries like every other (`_close`). While a judgement or a report of the ticket holds that row the close
answers that the ticket still waits, and the worker ends the ticket, with the placement made meanwhile, as soon as the
row is free. The limit of this: a `close` that overtakes the first poll of its own ticket finds no ticket and ends none,
and that poll may open the ticket after it. No request asks for that ticket any more, so its lease ends it, with its
grant or its unstarted placement (`LEASE`, `runplace.ATTEMPT_LEASE`).

Without the placement lock (`_unjudged`, ADR-1191): only a judgement may give a grant, so only a judgement takes the
placement lock. A `poll` that renews a live grant, waits out its retry time or waits for the release of its task never
counts a device and never sets a target (it only voids one). It takes the task, the session and its own ticket's row in
the order of the judged path, each `SKIP LOCKED`, and keeps them until its commit: a stop of the session, a close of the
task or a release mark (`capacity.marks`) commits before the poll reads the session, or waits until the poll committed,
so nothing the runner acts on is ever handed out for a session that was over by then. One `poll` takes no row at all:
that of a closed ticket of kind `work` whose session and task are not over and whose live placement, if any, stands
(`agent_hub.workplace.store.unjudged`). It starts nothing: the VM runs already, and the source only reads how it stands.
So it answers a running placement also while another transaction holds the task or the session, maybe the stop of the
session, and the next poll after that commit answers the end. While another transaction holds one of these rows any
other poll writes nothing, and its unlocked read answers only what is still true and harmless when it reaches the
runner: a wait, a move, a closed ticket, how a placement ended. Never a grant, because it could not renew it: the lease
might end during the runner's physical check and another start take the same room. A live placement only while the poll
holds the task and the session and just the ticket is held (a report), and none that is over and only waits to be
settled. Every other of those requests answers that the ticket waits (`Ended`), and the worker or the next poll renews
the grant, answers or settles the placement or ends the ticket under the rows.
A grant is only written under the placement lock, so the grants of a device
(below, "Several grants per device") and the order of its tickets hold. A new ticket and a ticket the
unlocked read finds due (no live grant, no release asked, its retry time passed) are left to the worker at once,
which reads every row again under the lock; one that became due after that read is handed over as well, after the
savepoint of `_unjudged` is rolled back. A poll of a
ticket of kind `run` (ADR-1776) takes the same way through `_unjudged_run`: a closed ticket, a ticket with a live
attempt (placed, accepted or running), one whose operation another ticket carries (`_carried`) and a ticket before its
retry time answer without the placement lock; a new run ticket and every other due one without a live attempt are
judged under it (`_dispatch_run`).

The disk decides like the RAM (contracts/changes/WORK-DISK.md, `agent_hub.capacity.disk`): the caller's own device
gets no grant while the disk of the VM does not fit there now (the ticket waits with the reason `disk` and holds
neither a grant of the device nor its turn), a target of a move must hold the disk now, and a start that no device can
ever hold ends at once with the state `impossible` and a message that names the disk - the ticket is closed, so no
poll waits for it. A start the hub does not place off its caller's device today (a CI check, a subagent, a session
without the move of `capacity.move`; "Room elsewhere" below) is impossible as soon as that device can never hold the
disk; a main session that may move is
impossible only while no other candidate of its task could ever hold it. Each ticket without a grant keeps the reason
of its latest judgement (`REASONS`), which the device monitoring counts (`waiting`).

Where only the disk of the caller's ready agent pool VMs (unassigned warm VMs of the sessions) closes the gap
(`disk.YIELD`), a target of a move with headroom comes first; only when the start stays on the caller (no target, a
subagent, a CI check, a cooldown, a `busy` release) does the hub grant it with the order to give that disk back
(`GRANT_YIELD`): the reserve yields only when it alone blocks the start, nothing assigned is touched, the work VM quota
still bounds the start, and the pool refills by itself once the disk is free again.

Every wait for the disk or for a move has an end (`BACKSTOP`): a ticket that waited that long for either ends with
`impossible` and the reason `wait`, also while another device could hold it later or while its task's release is
answered `busy` again and again; after a `busy` the hub asks no new release for `BUSY_HOLD`. The answer is final for
the ticket only: the session decides whether it asks again, for the same or a smaller size. Its message names the one
device a start of this path may use, and whether another device had room (`waited`). The time counts from the first
judgement that named the disk or a move, not from the ticket's first poll nor from the judgement before (`_rollout`,
`counted`), so a start that waited for memory or its turn is not ended by the first short lack of disk (production
2026-12-28: a test VM ended 320 s after its request "for lack of disk"; its device lacked memory), also when nothing
judged it for longer than the backstop. A ticket whose reasons alternate still ends by the runner's deadline for the
whole wait.

During a rollout (PR 3021): while a release request holds the caller's device closed (`hub.device`
`placement_paused_release`, at most `ROLLOUT_MAX`), no room comes free by a move, because the devices take no session,
so a start that waits is not ended for it: the backstop does not end the ticket, each judgement without a grant marks it
(`hub.work_start.rollout_at`), as does the answer to a request whose judgement is left to the worker while it holds the
ticket's row (`later.left`), and the backstop counts anew from the last mark. The waiting answer then carries the
added field `rollout`, and the runner's own queue deadline counts from the last such answer (`WorkVms._central_start`).
This holds for every kind of start, since the cause is the same; each of them reads it with one statement by primary
key.

The test VM of a `test.run` on the session's own device has the kind `work` while `placed_test_runs` is off. Its running
operation keeps the task from a move (`marks.busy`), so it waits for that device alone. Whatever its kind, the test VM
of a `test.run` has to leave free what the hub keeps on a device for the guaranteed share of the measuring runs, for at
most `agent_hub.measuring.share.WAITED` after its request (`_spare`, `_admit_run`).

Only the end of its session or task ends a start before its time (`over`), whatever else the hub holds of the session: a
device asks only for a session it runs, and its reports of that session come later than its request, by more than half
an hour in production on 2026-12-31. Until then the hub reads a session that works as starting or suspended, and ending
the ticket for it refused every work VM with "The central VM request ended.". A session suspended for being idle keeps
its waiting start as well, as it keeps a placed run.

Several grants per device (ML-15 of docs/platform/runner-host-inventory.md, defect b): a device whose free room the hub
knows - it reports its measured disk (`disk.CONTAINER_FREE`, DISK-MEASURED.md) and its free RAM (`memory_free_mib`),
`several` - holds several open grants at once, each within its room: a further start there needs its disk to fit now
with every grant counted (`disk.judge` with the reservations of `diskroom.RESERVED_SQL`, which hold every grant made
since the device measured, read after the placement lock) and its reported RAM to cover it and everything booked there
(`room.booked_many`: the open grants, the moves to it and the children placed there; with the switch `central_images` on
also the RAM of the live image builds placed there that its report does not show yet, `Reserved.image_memory_mib`), by
the RAM test of every other device's room (`room.covers`, which `room.has_room` applies). The placement lock
serializes the judgements, so the second of two starts judged at once reads the first one's grant and never takes the
same room twice; where the room holds only one of them, the other waits with the reason `disk` or `busy`. The first
grant of a device is judged as before (its runner's physical check decides the RAM and the cores, `refuse`), and a
further one never weakens it: the runner checks each start again under its own slot lock. A device that does not
report those figures (a runner before DISK-MEASURED.md, the class figures of WORK-DISK.md alone, which hold no
reservation) holds one open grant at a time, as before (`_offering`): the hub could not count several grants against
its disk. Before, every device held one open grant at a time - each held 10 to 15 s while its VM booted -, so a device
with room for many work VMs started one at a time (production 2026-12-22).

The one-core rule of the work VMs (ADR-2054, the switch `work_vm_one_core_all`): while it is on, a
ticket of the kind `work` above `agent_hub.sessions.work_cap.start_cap` ends at once with `impossible` and the reason
`cap`, whatever the device asks; the kinds `ci` and `run` are judged as before. The test VM of a `test.run` is not
under the rule (the wrong reading of the owner's words corrected on 2026-12-24): its start has the kind `work` as well,
so a larger ticket is judged as before only while its source names it the test VM (`Request.scope` `run`, which a
runner names while the device state carries `work_start_scope`) and the session has an accepted or executing `test.run`
the asking device registered (`_test_running`); every other start of the session stays under the rule meanwhile
(`_exempt`). A start that names no scope, from a runner below `agent_hub.device.runner_version.KEPT_DISK_VERSION` or
from a newer one on stale device state, is one of an older runner: its larger ticket is judged by `_test_running` alone,
as before, it is never placed (`dispatch`), and its own device holds its ordinary starts to the cap at each try. The
runner itself holds the session's other VMs to the cap as well (`work_cap_scopes` of the device
state), also while a ticket waits and before it takes a placement
(`agent_runner.workvm.manager.WorkVms._central_start`).

Room elsewhere (ADR-2020 D-2020-14, ML-18 of docs/platform/runner-host-inventory.md): every judgement that gives no
grant records on the ticket whether another eligible device of the task passed the tests a grant there would need
(`_room_elsewhere`): it offers the size and may take a grant beside its open ones (`_offering`), is eligible and not
strained by the scheduler's judgement, its disk fits now with what the hub granted there since it measured
(`disk.judge` with the candidate's reservations), and its RAM covers the start with everything booked there
(`room.has_room` with `room.booked_many`, at most `WEIGHED` devices read per judgement, shared with the move). A
judgement that asks a move
records true (its target passed the same tests). `hub.work_start.room_elsewhere` keeps true once it was true
(migration `20261222190010_work_start_room_elsewhere`): it is the measure of the binding that ML-18 ends - a ticket of
the kind `work` that waited more than 60 s, or got no grant, while it was true waited only because the start is bound
to its session's device. That binding is not a rule (D-2020-14) and ends with the second part of ML-18
(`agent_hub.workplace.store`): while the switch `work_vm_anywhere` is on, the caller announced `work.placed` and its
runner is of `agent_hub.device.runner_version.KEPT_DISK_VERSION` or newer, a start
of the kind `work` that names its scope - a main session's and a subagent's alike - is placed on the first eligible
device with room by the order of ADR-1452, the caller's own device one candidate among the others, without `stay()`,
`stays` or a move of its task (`rebalance.consider` is not called), and a judgement without a placement records
`room_elsewhere` false (no other device had room, or it would have been placed there). Otherwise the caller's own
device is still the only device a work VM starts on, a subagent's and a CI check's included (`pinned`), and a main
session reaches another device only by the move of its task (`_move`). The kind `ci` stays on its controller until
ML-20.
The switch gates only new placements. A ticket the hub placed while it was on and that comes back on this path (the
switch went off, its caller lacks `work.placed` or `KEPT_DISK_VERSION`, or its poll names no scope) is never
answered as the caller's own grant: a grant on another device than its caller, a live placement or a size of another
class (`_foreign`) makes it judged anew under the placement lock in the caller's class, its unstarted placement
withdrawn (`work.withdraw`: the target deletes the VM); a close ends that placement too (`_close`), and a closed
ticket whose VM started on a placement answers it. The placement's reports and its cancel stay served
(`agent_hub.workplace.routes`); a VM that runs is ended by its source or, once the switch is off, by the job
`workplace.switched_off` (`agent_hub.workplace.jobs`).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from agent_hub.audit.chain import without_audit_lock
from agent_hub.auth.fields import ModelId
from agent_hub.capacity import disk, marks, rebalance, room
from agent_hub.capacity.held import ELSEWHERE, held_back, kept
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import is_uuid7
from agent_hub.device.features import CAPACITY_MOVE, announced
from agent_hub.errors import HubError
from agent_hub.features import PLACED_TEST_RUNS, Switches
from agent_hub.measuring import share
from agent_hub.runplace import relay as runrelay
from agent_hub.runplace import store as runplace
from agent_hub.scheduler import load, occupancy
from agent_hub.scheduler import settings as scheduler_settings
from agent_hub.scheduler.core import Candidate, Capacity, failing_last, judge
from agent_hub.sessions import work_cap
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.vm_size import CLASSES, disk_gib, memory_mib, offered_sql
from agent_hub.workplace import store as work

LEASE = timedelta(seconds=30)
RETRY = timedelta(seconds=3)
NOT_PLACED_RUN = "NOT (kind = 'run' AND reason IS NULL)"
"""Leaves out a run ticket whose start is placed (ADR-1776): `runplace.place` clears its reason and every wait sets one,
so an open run ticket without a reason has a live attempt. From `accepted` on it holds no grant (`runplace.ACCEPTED`)
while its workspace streams; it is no waiting start of its caller (`waiting`) and holds no turn of it (`AHEAD`)."""
AHEAD = (
    "SELECT 1 FROM hub.work_start w WHERE w.closed_at IS NULL AND w.target IS NULL AND w.seq<%s AND w.caller=%s"
    " AND w.expires_at>%s AND w.retry_at BETWEEN %s AND %s AND w.reason IS DISTINCT FROM %s"
    f" AND {NOT_PLACED_RUN} AND {work.LIVE_WORK_PLACEMENT} LIMIT 1"
)
"""An older ticket of the same device that is due (`dispatch`, `_dispatch_run`: the device's own starts keep their
order); neither a placed run (`NOT_PLACED_RUN`) nor a placed work VM (`workplace.store.LIVE_WORK_PLACEMENT`, ML-18)
holds a turn."""
IMPOSSIBLE = "impossible"
"""The final answer to a start that no device of its session can ever hold (module docstring)."""
GRANT_YIELD = "grant_yield"
"""The judgement of a grant on the caller's device whose disk fits only with its ready agent pool VMs' disk
(`disk.YIELD`): the answer `{state: grant_yield}`, the hub's order to give that disk to the start (the runner claims
only unassigned pool VMs, `agent_runner.vm.pool.Pool.claim_ready`)."""
TURN, BUSY, DISK, MOVING, REFUSED = "turn", "busy", "disk", "moving", "refused"
PENDING = "pending"
"""The answer's reason of a run ticket not judged yet (never stored)."""
INELIGIBLE = "ineligible"
"""A `test.run` no device of the workgroup may take as a placed run now (`_admit_run`); judged again every retry."""
REASONS = (TURN, BUSY, DISK, MOVING, REFUSED, INELIGIBLE)
"""Why a ticket has no grant (`hub.work_start.reason`, migration `20261218034512_work_start_reason`): an older due
ticket of the device goes first (`turn`), the device holds another open grant, or, where it may hold several (module
docstring "Several grants per device"), its reported RAM does not cover the start beside them (`busy`), the disk does
not fit now (`disk`), the task's release to another device was asked (`moving`), or the device refused its grant
physically (`refused`). A ticket not judged yet has none. The answer `waiting` of a judgement of the kinds `work` and
`ci` names it with the figures of the caller's device in the added field `held_back` (ML-16, `agent_hub.capacity.held`);
the hub's worker judges after an answer, so the polls after that judgement carry it (`agent_hub.capacity.later`)."""
WAIT = "wait"
"""The reason of the answer `impossible` when the backstop ended a wait (`BACKSTOP`); `disk` when no device can ever
hold the size."""
MODEL = "model"
"""The reason of the answer `impossible` of a run whose model access the hub refuses (`_model_refused`, ADR-2970)."""
BACKSTOP = timedelta(seconds=300)
"""The longest a ticket waits without a break for the disk or for the move of its task (`BOUNDED`, `counted`): then the
hub ends it with `impossible` and the reason `wait`, whatever another device might give later or however often a move is
answered `busy` - a wait without an end is a bug (owner, 2026-12-03). It ends the ticket well before the runner's own
deadline (`decisions.queue.workvm_s`, 900 s), so the session learns why at once and asks for less or again on its own
decision, never by a silent repetition. The time a rollout holds the caller's device closed does not count
(`_rollout`)."""
ROLLOUT_MAX = timedelta(minutes=60)
"""The longest pause of a release request that keeps a waiting start from the backstop (`_rollout`): a rollout closes
the devices for 15 to 30 minutes, and one that ended early without opening a device never keeps a start for ever."""
BOUNDED = frozenset({DISK, MOVING, INELIGIBLE})
"""The reasons the backstop bounds: a wait for room that only ending VMs or a move can give. The queue of a device
with room (`turn`, `busy`) and the runner's physical refusal (`refused`) keep the runner's deadline."""
BUSY_HOLD = timedelta(seconds=60)
"""After the device answered a release of the session `busy` (`hub.session.release_outcome`, a turn or an operation of
the task runs, `agent_hub.capacity.marks.settle`), the start asks no new release for this long: the hub does not ask the
same busy device again every retry interval, and the backstop ends the wait if the task stays busy. None of the
existing windows does this job: `rebalance.cooling` (`marks.MOVE_COOLDOWN`) holds a task after a move that happened,
`rebalance.requested_lately` with `REBALANCE_PER_ROUND` bounds the releases one source device is asked per round of
the job, and `marks.busy` tells from the hub's own data whether a task is busy before it asks; this one holds after
the device itself answered `busy` to the session's last release (`hub.session.release_outcome`)."""
Verdict = tuple[str, str | None]
"""The state of a judged ticket and the reason it has no grant (None with a grant)."""
Judgement = tuple[str, str | None, bool | None]
"""A `Verdict` and whether another eligible device had room for the start (module docstring, "Room elsewhere"); None
with a grant, which records nothing."""
Eligible = tuple[tuple[int, Candidate, Any], ...]
"""The eligible candidates of a judgement in the scheduler's order (`agent_hub.scheduler.core.Judged.eligible`)."""
WEIGHED = 4
"""The targets of a move one admission weighs with their bookings at most, the least occupied first, among those with
room by their reported RAM (ADR-1191: each costs a few statements, so the call stays within its maximum however many
devices the workgroup has)."""


class Declared(BaseModel):
    """The resource declaration of a `test.run`'s command (ADR-390): its cores and, where it names them, its RAM and
    disk. A placed run goes only to a device whose class's table holds all three (`run_classes`)."""

    model_config = ConfigDict(extra="forbid")
    cpus: int = Field(strict=True, ge=1, le=64)
    memory_mib: int | None = Field(strict=True, ge=1, le=1048576)
    disk_gib: int | None = Field(strict=True, ge=1, le=65536)


class RunModel(BaseModel):
    """The model access a `test.run` asks for (ADR-2970, `agent_hub.runplace.relay`): the models its command may call
    and the tokens all its requests may use together."""

    model_config = ConfigDict(extra="forbid")
    models: list[ModelId] = Field(min_length=1, max_length=4)
    max_tokens: int = Field(strict=True, ge=1, le=20_000_000)

    @field_validator("models")
    @classmethod
    def _once(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("each model once")
        return value


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: UUID
    ticket: str = Field(pattern=r"^[0-9a-f]{16}$")
    cpus: int = Field(strict=True, ge=1, le=64)
    kind: Literal["work", "ci", "run"]
    action: Literal["poll", "refuse", "close"]
    operation_id: UUID | None = None
    """The `test.run` operation of a start of kind `run` (required there, refused on any other kind)."""
    declared: Declared | None = None
    """The run's resource declaration (kind `run` only; null without one)."""
    model: RunModel | None = None
    """The model access the run asks for (kind `run` only; absent: none)."""
    vault: list[UUID] | None = Field(default=None, min_length=1, max_length=16)
    """The vault items the run opens on its target, each once (kind `run` only; absent: none). The hub cannot read the
    operation's sealed parameters, so the source names them with the ticket (`agent_hub.runplace.store.opens_item`)."""
    unready: Literal["image", "volume", "boundary"] | None = None
    """Why the caller's own device can start no new work VM now (a `poll` of the kind `work` only; ML-18): its work
    image is missing, the volume of its slot homes is away or its network boundary does not hold. The judgement leaves
    that device out (`agent_hub.workplace.store.admit`)."""
    scope: Literal["task", "session", "browser", "run"] | None = None
    """What the work VM is for, as the scope the source's own executors set (kind `work` only): `run` is the test VM of
    one `test.run`, every other scope an ordinary work VM. Absent, from any runner version (below
    `runner_version.KEPT_DISK_VERSION`, or one whose device state is stale): judged as the start of an older runner, by
    the session's `test.run` alone (`_exempt`), and never placed on another device (`dispatch`). `run` lifts the
    one-core rule only while the session's `test.run` runs; a placement keeps the scope for its target
    (`agent_hub.workplace.store.place`)."""
    _grant: datetime | None = PrivateAttr(None)
    """Of a refusal the hub kept because the ticket's row was held (`later.left`): the grant it gives back, by its
    `hub.work_start.granted_at`, which only a new grant changes, never a renewal. Never part of a request."""

    @model_validator(mode="after")
    def _unready_poll(self) -> Request:
        """As the contract: only the poll of a work start names `unready`, and then a reason, never null. A poll the hub
        itself goes on with as a kept refusal (`refusing`, a copy) keeps it."""
        if "unready" not in self.model_fields_set:
            return self
        if self.unready is None or self.kind != "work" or self.action != "poll":
            raise ValueError("unready is given with the poll of a work start and names a reason, never null")
        return self

    @model_validator(mode="after")
    def _scope_of_work(self) -> Request:
        """As the contract: only a work start names its scope, and then one, never null."""
        if "scope" in self.model_fields_set and (self.scope is None or self.kind != "work"):
            raise ValueError("scope is given with a work start and names a scope, never null")
        return self

    @field_validator("vault", mode="before")
    @classmethod
    def _items_as_ids(cls, value: object) -> object:
        """As the contract: each ID is a UUIDv7 in its one lower-case form (`crypto.ids`), checked as it came, because
        `UUID` also takes the other versions and spellings."""
        if isinstance(value, list) and not all(is_uuid7(item) for item in value):
            raise ValueError("each item is a lower-case UUIDv7")
        return value

    @field_validator("vault")
    @classmethod
    def _items_once(cls, value: list[UUID] | None) -> list[UUID]:
        """As the contract: a list of different items, never null. In one order, as the ticket keeps them."""
        if value is None or len(set(value)) != len(value):
            raise ValueError("each item once, never null")
        return sorted(value)

    @property
    def kept(self) -> bool:
        """Whether this is a kept refusal, bound to one grant."""
        return self._grant is not None

    def polling(self) -> Request:
        """The same start as a poll."""
        return self.model_copy(update={"action": "poll"})

    def refusing(self, grant: datetime | None) -> Request:
        """The same start as the refusal of the grant given at `grant`; None: of whatever grant the ticket holds."""
        changed = self.model_copy(update={"action": "refuse"})
        changed._grant = grant
        return changed

    def refuses(self, granted_at: datetime | None) -> bool:
        """Whether the request refuses the grant its ticket holds (`granted_at`, None without one): a refusal as it
        comes does, a kept one only the grant it is bound to. For every other grant it is a poll."""
        return self.action == "refuse" and (self._grant is None or granted_at == self._grant)

    def ask(self) -> runplace.Ask | None:
        """`model` as the hub binds it to the operation (`runplace.check_operation`)."""
        return None if self.model is None else (tuple(self.model.models), self.model.max_tokens)


def _admit(
    db: room.Connection,
    task: TaskRow,
    source: room.Device,
    req: Request,
    now: datetime,
    *,
    need: int,
    disk_need: int,
    online: int,
    effects: Effects,
    pinned: bool,
    cooling: bool,
    refused: bool,
    turn: bool,
    spare: Mapping[str, share.Room],
    reads: disk.Reads | None = None,
) -> Judgement:
    """`grant` on the caller's device, `moving` when the task's release to a better device was asked, `impossible`
    when no device the start may use can ever hold its disk, else `waiting`, each with the reason it has no grant
    (`REASONS`) and, without a grant, whether another eligible device had room for it (module docstring, "Room
    elsewhere"). The caller's own device is the fallback whatever its reported RAM strain: its runner frees room at the
    start (idle VMs give way, ADR-364), and its physical check with `refuse` decides (13-work-vm.md section 2). Its
    disk is judged first (`agent_hub.capacity.disk`): a start whose disk does not fit there now gets no grant there, so
    it never takes a grant of the device only to refuse it; beside the grants open there it needs its room by the hub's
    figures (`_beside`, module docstring "Several grants per device"). `source`: the caller's device as `dispatch` read
    it, whose capacity also sizes the grant's disk (`disk.clone_mib`). `reads`: the call's disk reservations, given by
    a caller that reads the caller's own again for the answer's `held_back` (ML-16) without a statement more. `spare`:
    the room kept free for the measuring runs, by device (`_spare`)."""
    caller = str(source.device_id)
    # the disk reservations of this judgement, each device's read once (V23 of the hub call inventory): `dispatch`
    # holds the placement lock already, under which every promise of disk is written, so the first read of a device is
    # the deciding one (#1855, ADR-1452) and the candidates, their refresh and the plan of a move take it from here
    reads = disk.Reads(db, now) if reads is None else reads

    def local_reserved() -> disk.Reserved:
        """The caller's reservations: what the hub granted there since it measured counts as taken (#1855: a closed
        grant whose VM the next heartbeat does not show yet, a session VM created meanwhile), never the ticket judged
        now (its grant is void), and the RAM of its live image builds (`Reserved.image_memory_mib`). Read with the
        workgroup's candidates where the judgement reads them first, and never twice (`reads`)."""
        return reads.of([caller]).get(caller, disk.NONE)

    def local_disk() -> disk.Fit:
        """The disk on the caller, judged with its reservations (`local_reserved`)."""
        return disk.judge(source.capacity, disk_need, reserved=local_reserved())

    free = caller in _offering(db, [caller], req.cpus, now)
    # the bookings of the devices weighed in this judgement (`room.booked_many`, `_weigh`), shared by the move and the
    # record of room elsewhere: at most `WEIGHED` devices are read, however both use them (ADR-1191)
    bookings: dict[str, int] = {}

    def judged(verdict: Verdict, eligible: Eligible | None = None) -> Judgement:
        """`verdict` with the record of room elsewhere when it gives no grant; `eligible`: the candidates this
        judgement ranked already, else read now without taking a turn of the scheduler (it decides nothing)."""
        state, reason = verdict
        if state in ("grant", GRANT_YIELD):
            return state, reason, None
        if eligible is None:
            eligible = _eligible(
                db,
                task,
                caller,
                cpus=req.cpus,
                now=now,
                online=online,
                disk_need=disk_need,
                locked=False,
                reads=reads,
            )[2]
        return state, reason, _room_elsewhere(db, caller, eligible, need=need, now=now, bookings=bookings)

    def stay(local: disk.Fit) -> Verdict:
        """The judgement on the caller's own device (the reason with the most to say first), whose disk judges as
        `local`: a grant with the order to give the ready agent pool's disk back (`GRANT_YIELD`) where only that disk
        lets the start fit."""
        if local not in (disk.FITS, disk.YIELD):
            return "waiting", DISK
        if not free:
            return "waiting", BUSY
        if refused:
            return "waiting", REFUSED
        if turn:
            return "waiting", TURN
        reserved = local_reserved()
        own = Candidate(caller, online=True, capacity=source.capacity, reserved=reserved)  # no CPU is judged here
        if share.lacks(spare, own, req.cpus, need) or not _beside(
            db, caller, source.capacity, need=need, local=local, now=now, reserved=reserved
        ):
            return "waiting", BUSY  # the room is kept for a measuring VM, or the grants open there hold it
        return (GRANT_YIELD if local == disk.YIELD else "grant"), None

    if pinned:
        # Today's state, not a rule (module docstring, "Room elsewhere"): a CI check runs on its controller and, while
        # the switch `work_vm_anywhere` is off, the caller lacks `work.placed` or its runner is below
        # `runner_version.KEPT_DISK_VERSION` or unknown, a subagent's work VM starts on its session's device, so only
        # the caller's device is judged for the grant - and a disk it can never hold ends the start. With the switch
        # on, the feature and the version a work start never reaches here (`agent_hub.workplace.store`, where nothing
        # is pinned but the kind `ci`). Without a grant the other devices are judged for the record (their reservations
        # read then, the caller's not again).
        local = local_disk()
        return judged((IMPOSSIBLE, DISK) if local == disk.NEVER else stay(local))
    if cooling or _answered_busy(db, req.session_id, now):
        # a session moved a moment ago stays until its cooldown ends (ADR-631), one whose release the device answered
        # `busy` a moment ago is not asked again yet (`BUSY_HOLD`); then it may move again, and the backstop bounds it
        return judged(stay(local_disk()))
    # the workgroup's devices are read once: the plan of a move (`room.plan`) takes the same rows, read in this
    # transaction with nothing written since (ADR-1191: each read of them costs a statement over every device); their
    # disk reservations, the caller's among them, in one statement that the caller's judgement reads as well
    read, candidates, eligible = _eligible(
        db, task, caller, cpus=req.cpus, now=now, online=online, disk_need=disk_need, locked=True, reads=reads
    )
    local = local_disk()
    if _move(
        db,
        task,
        req=req,
        now=now,
        source=source,
        eligible=eligible,
        # the caller keeps its place only where its disk fits now: where it would need its warm agent pool, a target
        # with headroom is weighed first, and the pool gives its disk only when no move is to be had (`stay`)
        stays=local == disk.FITS,
        need=need,
        online=online,
        effects=effects,
        read=read,
        reads=reads,
        bookings=bookings,
    ):
        return "moving", MOVING, True  # its target passed the tests of room elsewhere
    if local == disk.NEVER and not _ever_elsewhere(db, caller, candidates, req.cpus, disk_need):
        return judged((IMPOSSIBLE, DISK), eligible)
    return judged(stay(local), eligible)


def _eligible(
    db: room.Connection,
    task: TaskRow,
    caller: str,
    *,
    cpus: int,
    now: datetime,
    online: int,
    disk_need: int,
    locked: bool,
    reads: disk.Reads,
) -> tuple[list[Candidate], list[Candidate], Eligible]:
    """The workgroup's candidates as read (`load.candidates`), those of the task (its owner, program and model), and,
    in the scheduler's order, the eligible ones a start could go to: the caller, and every other device that offers the
    size and may take a grant beside its open ones (`_offering`), whose free CPU holds it and whose disk fits now.
    `locked`: the judgement may give a grant or ask a move and takes its turn of the scheduler (`load.refreshed`); false
    for the record of room elsewhere alone, which decides nothing. `reads`: the judgement's disk reservations, read
    after the placement lock once per device (`disk.Reads`): the candidates and their refresh take the same."""
    read = load.candidates(db, task.wg_id, now, online, reads=reads)
    found = load.inputs(db, task.wg_id, now, online, owner=task.owner_id, task=task.id, read=read)
    candidates = load.with_model(db, found.candidates, load.task_model(db, task.id))
    allowed = _offering(db, [item.device_id for item in candidates if item.device_id != caller], cpus, now)
    available = [
        item
        for item in candidates
        if item.device_id == caller
        or (
            item.device_id in allowed
            and not item.cpu_short(cpus)
            and disk.judge(item.capacity, disk_need, reserved=item.reserved) == disk.FITS
        )
    ]
    return read, candidates, judge(load.refreshed(db, available, locked=locked, reads=reads), now, strain=True).eligible


def _room_elsewhere(
    db: room.Connection, caller: str, eligible: Eligible, *, need: int, now: datetime, bookings: dict[str, int]
) -> bool:
    """Whether a device of `eligible` other than the caller has room for the start (module docstring, "Room
    elsewhere"): its reported RAM covers the start (a test in memory), then with everything booked there. The bookings
    are read for at most `WEIGHED` devices per judgement, together with those the move read (`bookings`, filled in
    here); once that many are read, a device not yet read is passed and the devices read already are still judged, and
    when none of them has room the answer is false (ADR-1191: a bounded number of statements). The devices it may read
    are read together first (`_weigh`), so the number of statements depends neither on the devices nor on the moves
    booked there."""
    roomy = [item for _, item, _fit in eligible if item.device_id != caller and room.has_room(item, need, 0)]
    fetched = _weigh(db, [item.device_id for item in roomy], bookings, now)
    for item in roomy:
        if item.device_id not in bookings:
            if len(bookings) >= WEIGHED:
                continue
            bookings[item.device_id] = fetched[item.device_id]
        if room.has_room(item, need, bookings[item.device_id]):
            return True
    return False


def _weigh(db: room.Connection, devices: list[str], bookings: dict[str, int], now: datetime) -> dict[str, int]:
    """The bookings (`room.booked_many`) of the first devices of `devices` this judgement did not read yet (not in
    `bookings`), as many as `WEIGHED` leaves: exactly those its callers weigh in turn, read in one batch - a fixed
    number of statements, where `room.booked_mib` per device read each moving task's need on its own (ADR-1191). No
    device left: no statement."""
    fresh = [device for device in dict.fromkeys(devices) if device not in bookings][: max(WEIGHED - len(bookings), 0)]
    return room.booked_many(db, fresh, now) if fresh else {}


def _move(
    db: room.Connection,
    task: TaskRow,
    *,
    req: Request,
    now: datetime,
    source: room.Device,
    eligible: tuple[tuple[int, Candidate, Any], ...],
    stays: bool,
    need: int,
    online: int,
    effects: Effects,
    read: list[Candidate],
    reads: disk.Reads,
    bookings: dict[str, int],
) -> bool:
    """Whether the task's release to a target of `eligible` was asked; `stays`: the caller's own device holds the
    start's disk now, so it comes first where it ranks; `read`: the workgroup's candidates `_admit` read, which the
    plan of the move takes instead of reading them again, and `reads` their disk reservations; `bookings`: the
    bookings read in this judgement, filled in here (`_room_elsewhere` reads none of them again).

    ADR-1452: the order `judge` returns (the smallest occupancy first, the load score only between equal devices).
    A target without room by its reported RAM is passed in memory. The bookings of a device are read only once it is
    weighed as the target of a move, for at most `WEIGHED` devices (ADR-1191: a bounded number of statements, never
    one per candidate of the workgroup); without any target of a move, or once that many targets had no room after
    their bookings, the search ends and the start stays where it is. The targets it may weigh are read together first
    (`_weigh`: a fixed number of statements, whatever the devices and the moves booked there)."""
    found = _targets(
        db,
        task,
        source=source,
        eligible=eligible,
        stays=stays,
        need=need,
        now=now,
        online=online,
        read=read,
        reads=reads,
    )
    if found is None:
        return False
    plan, targets = found
    fetched = _weigh(db, [item.device_id for item, _placement, _candidate in targets], bookings, now)
    for item, placement, candidate in targets:
        if len(bookings) >= WEIGHED:
            return False  # that many targets had room only before their bookings: the start stays here, and the
            # next judgement of this ticket (it waits again after a `refuse`) or the rebalance job weighs again
        booked = fetched[item.device_id] if item.device_id in fetched else bookings[item.device_id]
        bookings[item.device_id] = booked
        if not room.has_room(item, need, booked) or not room.has_room(candidate, plan.need_mib + need, booked):
            continue
        chosen = replace(plan, candidates=(placement,), judged=(candidate,), need_mib=plan.need_mib + need)
        # A busy task cannot be moved by dispatching another copy of its command: it starts where it is.
        return rebalance.consider(
            db, source, (task.id, req.session_id), now, online=online, effects=effects, chosen=chosen
        )
    return False


def _targets(
    db: room.Connection,
    task: TaskRow,
    *,
    source: room.Device,
    eligible: tuple[tuple[int, Candidate, Any], ...],
    stays: bool,
    need: int,
    now: datetime,
    online: int,
    read: list[Candidate],
    reads: disk.Reads,
) -> tuple[room.Plan, list[tuple[Candidate, Any, Candidate]]] | None:
    """The plan of a move (`room.plan`, read once the first device other than the caller comes up, `room.for_moves`)
    and, in the order of `eligible`, the targets `_move` weighs with their bookings: `(item, placement, candidate)` of
    every device of the plan that has room by its reported RAM before its bookings (a test in memory, no statement),
    up to the caller where it `stays` (the start stays there, so no device after it is weighed). None when no device
    other than the caller came up before it, or the plan has no candidate (no device may take a move of this task:
    `capacity.move`, room)."""
    plan: room.Plan | None = None
    targets: list[tuple[Candidate, Any, Candidate]] = []
    for _, item, _fit in eligible:
        if item.device_id == source.device_id:
            if stays:
                break  # the caller's own device comes first: the start stays there
            continue  # its disk does not fit there now: the devices after it are weighed as targets as well
        if plan is None:
            plan = room.for_moves(db, room.plan(db, task, source, now, online, read=read, reads=reads))
        if not plan.candidates:
            return None
        matches = [(p, c) for p, c in zip(plan.candidates, plan.judged, strict=True) if p.device_id == item.device_id]
        if not matches:
            continue
        placement, candidate = matches[0]
        if room.has_room(item, need, 0) and room.has_room(candidate, plan.need_mib + need, 0):
            targets.append((item, placement, candidate))
    return None if plan is None else (plan, targets)


def _admit_run(
    db: room.Connection,
    task: TaskRow,
    device: UUID,
    req: Request,
    *,
    seq: int,
    now: datetime,
    online: int,
    turn: bool,
    since: datetime,
) -> tuple[Verdict, dict[str, Any] | None, tuple[Capacity, disk.Reserved] | None]:
    """A start of kind `run` placed by itself (rule E-92, ADR-1774 gaps V2 and V3, ADR-1776 section 2).

    **One path for every device, and no other.** Every device of the task's workgroup that may take a placed run - an
    active certified platform device or own device of the task's organization (`runplace.PARTICIPANT_SQL`) of a known
    class that announced `run.placed` and did not refuse or lose this ticket within
    `runplace.REFUSAL_HOLD` (`runplace.eligible_targets`), the caller's own device among them - is judged with the same
    checks, in the order of ADR-1452 (`_run_ranked`: the points a test VM needs, never those of a new session; the
    occupancy read after the placement lock):
    it offers the size in its own class and may take a grant beside its open ones (`_offering`), has the CPU free, holds
    the disk of the size in its class now (`disk.judge` with the hub's reservations of #1855, read once after the
    placement lock, which `dispatch` holds already, and taken by the candidates' refresh as well, `disk.Reads`; a
    placed run reserves its disk on its target, `diskroom.RESERVED_SQL`), and its reported RAM covers the size and
    everything booked on it (`room.has_room` with `room.booked_many`: the bookings of every ranked device read at
    once, so the last ranked device is weighed exactly like the first - no device is skipped for the cost of reading
    it, ADR-1191). Only the
    targets' classes count: the caller's class and the sizes it offers decide nothing. The first device that passes
    gets the attempt (`runplace.place`), also when it is the caller's own device: the run then takes the same placed
    path - order, stream, start and result through the hub - as on any other device (rule E-92). A `test.run` never
    gets a grant on its caller by another way: there is no local shortcut, also not when no target is eligible, and a
    caller without the keys or the feature of placed runs gains no permission by it. The session stays where it is;
    no release, no move, no other VM touched.

    **One authorization per operation.** An operation that already has a live attempt or one that started under
    another ticket (a duplicate delivery, a repetition after a restart) never comes here: `_dispatch_run` answered
    that attempt with `duplicate` before (`_carried`), and no second attempt is made (the unique indexes of migration
    `20261219103000_run_placement` hold it at the database as well). The operation itself was verified before
    (`runplace.check_operation`).

    **Fairness and waiting.** While an older ticket of the same caller is due (`turn`) this one waits one retry
    interval, so the caller's starts keep their order. When no device can take it now the ticket waits visibly with
    its reason - `ineligible`: no device of the workgroup, the caller included, may take a placed run now (keys,
    feature, version, a refusal within the hold); `disk`: no eligible device holds the disk now; `busy`: one does, but
    its grant, CPU or RAM holds it back; `refused`: only a device held back after its refusal could take it - and is
    judged again after `RETRY`, so a device that comes free, comes online or is updated later takes it. The backstop
    bounds the waits `ineligible` and `disk` (`BOUNDED`); `turn`, `busy` and `refused` keep the runner's deadline
    (`WORKVM_QUEUE_SECONDS`), as every other start. `impossible` only when no eligible device can ever hold the disk of
    the size.

    **Room kept for the measuring runs** (`agent_hub.measuring.share`): on a device kept for their guaranteed share the
    run has to leave the kept room free, until its ticket waited for `share.WAITED` from `since`, its creation.

    The third value: the caller's capacity and disk reservations as the judgement read them, for the figures the ticket
    keeps (`HELD_SQL`); None where it read none: a ticket that waits its `turn`, or a caller that is no candidate."""
    caller = str(device)
    assert req.operation_id is not None
    if turn:
        return ("waiting", TURN), None, None
    # the workgroup's devices as they are, never judged as the target of a new session: a test VM needs no room for a
    # session VM, no class that offers the session VM's size (`run=True`: only the organization rule of the classes),
    # no program runtime, no model and no wrap of the owner's credential key (ADR-1774 section 1 points 3 to 5); its
    # own conditions are those of `runplace.eligible_targets` and `_run_ranked`
    # the disk reservations of the targets read once (V23, V66 of the hub call inventory): `dispatch` holds the
    # placement lock already, so the candidates' read is the deciding one and their refresh after the ranking takes it
    reads = disk.Reads(db, now)
    candidates = load.candidates(db, task.wg_id, now, online, run=True, reads=reads)
    figures = next(((item.capacity, item.reserved) for item in candidates if item.device_id == caller), None)
    classes, held = runplace.eligible_targets(
        db,
        caller,
        [item.device_id for item in candidates],
        seq,
        now,
        org=task.org_id,
        platform_only=req.model is not None,
        org_only=req.vault is not None,
    )
    wanted = run_classes(req.cpus, req.declared)
    sized = {
        item.device_id: cls for item in candidates if (cls := classes.get(item.device_id)) is not None and cls in wanted
    }
    if not sized:
        # a device of a wanted class held back after it refused or lost this ticket is no ineligibility: the run waits
        # `refused` (not bounded by the backstop) and is judged again once the hold is over (ADR-1776 section 2)
        return ("waiting", REFUSED if any(cls in wanted for cls in held.values()) else INELIGIBLE), None, figures
    offering = _offering(db, list(sized), req.cpus, now)
    sizes: dict[str, tuple[int, int]] = {}
    fits_somewhere = False
    for item in candidates:
        cls = sized.get(item.device_id)
        if cls is None:
            continue
        # the disk the target's clone really takes (#1901: never less than its work image's clone base), admitted and
        # reserved alike (`runplace.place` records it, `diskroom.RESERVED_SQL` counts it)
        target_disk = disk.clone_mib(item.capacity, disk.need_mib(req.cpus, cls))
        # the measured figures less what the hub granted there since (#1855), as every other grant is judged
        if disk.judge(item.capacity, target_disk, reserved=item.reserved) != disk.FITS:
            continue
        fits_somewhere = True
        if item.device_id in offering and not item.cpu_short(req.cpus):
            sizes[item.device_id] = (memory_mib(req.cpus, cls), target_disk)
    available = [item for item in candidates if item.device_id in sizes]
    ranked = _run_ranked(load.refreshed(db, available, reads=reads), now)
    booked = room.booked_many(db, [item.device_id for item in ranked], now)
    spare = share.kept(db, now, online, since=since) if ranked else {}
    for item in ranked:
        target_need, target_disk = sizes[item.device_id]
        if not room.has_room(item, target_need, booked[item.device_id]):
            continue
        if share.lacks(spare, item, req.cpus, target_need, booked=booked[item.device_id]):
            continue
        attempt = runplace.place(
            db,
            work_start=seq,
            operation_id=req.operation_id,
            session_id=req.session_id,
            task_id=task.id,
            source=caller,
            target=item.device_id,
            cpus=req.cpus,
            memory_mib=target_need,
            disk_mib=target_disk,
            now=now,
        )
        return ("placed", None), runplace.answer(attempt), figures
    # a device held back after it refused or lost this ticket is judged again once the hold is over (never for good):
    # it counts for whether the run can ever fit, so a refusal never turns a ticket `impossible` (ADR-1776 section 2)
    judged = {**sized, **{device: cls for device, cls in held.items() if cls in wanted}}
    ever = {
        item.device_id
        for item in candidates
        if item.device_id in judged
        and disk.judge(item.capacity, disk.need_mib(req.cpus, judged[item.device_id])) != disk.NEVER
    }
    if not ever:
        return (IMPOSSIBLE, DISK), None, figures
    # only a held device can ever take it: the run waits `refused` for the hold, not bounded by the backstop
    held_only = not fits_somewhere and ever <= set(held)
    return ("waiting", REFUSED if held_only else BUSY if fits_somewhere else DISK), None, figures


def _carried(db: room.Connection, operation: UUID, seq: int, now: datetime) -> dict[str, Any] | None:
    """`runplace.of_operation` for the run ticket `seq`, never with an attempt that is over before its start
    (`runplace.overdue`): the source ends its run for good on that answer, although nothing carries it. Such an attempt
    is settled first under the row of its own ticket (`Held` while another transaction holds that one), which leaves the
    operation free. It grants and places nothing, so it needs no placement lock: every poll of the ticket reads the
    attempt anew by this one rule, with that lock and without it, and nobody has to keep what a judgement of the
    ticket answered. One statement more for an attempt that has not started, five more to settle it."""
    other = runplace.of_operation(db, operation, seq)
    if other is None or other["placement_state"] not in ("placed", "accepted"):
        return other
    found = runplace.of_id(db, UUID(other["placement_id"]))
    if found.state in runplace.LIVE and runplace.overdue(found, now) is None:
        return other
    held = db.execute("SELECT 1 FROM hub.work_start WHERE seq=%s FOR UPDATE SKIP LOCKED", (found.work_start,))
    if held.fetchone() is None:
        raise Held
    current = runplace.live(db, found.work_start)
    if current is not None:
        runplace.settle(db, current, now)
    return runplace.of_operation(db, operation, seq)


def run_open(candidates: list[Candidate], now: datetime) -> list[Candidate]:
    """Of `candidates`, devices that may take a placed run by everything asked before (`_admit_run`), those a decision
    weighs: online, at the minimum runner version, not an unpaid platform device and with a fresh load score. One with
    repeated start failures is weighed as well, after every other one (`_run_ranked`). Never the points of a new
    session - its room, a class that offers its size (`load.candidates` with `run`), its workgroup's refusal, its
    subscription, model or keys - which a test VM does not need (ADR-1774 section 1)."""
    return [
        item
        for item in candidates
        if item.online and not item.below_minimum and not item.unpaid and item.load is not None and item.load.fresh(now)
    ]


def _run_ranked(candidates: list[Candidate], now: datetime) -> list[Candidate]:
    """The targets of a placed run (`run_open`) in the order of a decision (ADR-1452, `scheduler.core.order`), from the
    devices that hold the test VM's disk and CPU and offer its size (`_admit_run`); those with repeated start failures
    last (`failing_last`, point 8 of `scheduler.core`)."""
    return failing_last(run_open(candidates, now))


def run_classes(cpus: int, declared: Declared | None) -> tuple[str, ...]:
    """The classes a run of `cpus` cores may be placed on: those that offer the cores and whose table holds the run's
    resource declaration - its cores, and its RAM and disk where it names them (ADR-1085 D15, ADR-390). The target's
    class decides, never the caller's (rule E-92). `request_invalid` when no class holds them."""
    found = tuple(
        name
        for name, cls in CLASSES.items()
        if cpus in cls.cpus
        and (
            declared is None
            or (
                declared.cpus in cls.cpus
                and declared.memory_mib in (None, memory_mib(declared.cpus, name))
                and declared.disk_gib in (None, disk_gib(declared.cpus, name))
            )
        )
    )
    if not found:
        raise HubError("request_invalid")
    return found


def _run_sizes(cpus: int, classes: tuple[str, ...]) -> tuple[int, int]:
    """The RAM and disk a run ticket records before it is placed: the largest of the sizes of `cpus` cores among the
    `classes` it may go to (`run_classes`; the target's class decides once it is placed, `runplace.place`)."""
    return max(memory_mib(cpus, name) for name in classes), max(disk.need_mib(cpus, name) for name in classes)


RUN_TICKET_SQL = (
    f"SELECT w.seq, w.cpus, w.operation_id, w.closed_at, w.retry_at, w.created_at, w.reason, {runplace.ASK_SQL},"
    " w.vault_items FROM hub.work_start w WHERE w.session_id=%s AND w.ticket=%s AND w.caller=%s AND w.kind=%s"
    " FOR UPDATE OF w SKIP LOCKED"
)
"""The row of a run ticket and the model access of its operation (`_dispatch_run`, read by `ticket`), held until the
commit."""


def _dispatch_run(  # noqa: PLR0911, PLR0912 - closed, duplicate, placed, waiting, ended and unjudged answer apart
    db: room.Connection,
    device: UUID,
    req: Request,
    now: datetime,
    online: int,
    *,
    task: TaskRow,
    key: tuple[Any, ...],
    judge: bool = True,
) -> dict[str, Any]:
    """The admission of a `test.run` (kind `run`): never the legacy path of `_dispatch_legacy`. With `judge` False
    (`_unjudged_run`, without the placement lock) it answers only what places nothing and raises `_Judge` where a
    judgement is due: a new ticket, or an open ticket whose retry time has passed and whose operation no attempt
    carries.

    The operation is verified first (`runplace.check_operation`: a `test.run` of the authenticated session, its task
    and its device, accepted or executing, and the cores every earlier ticket of it named). The ticket is bound to it
    for good: a poll, a retry or a close of the same ticket with another operation or other cores is `409 id_conflict`.
    Then the ticket's live attempt is answered (its lease settled: a lease that ran out ends the attempt, on another
    device or on the caller's own alike), a closed ticket answers the attempt that started, an open ticket whose
    operation another ticket carries answers that one's attempt with `duplicate` (`_carried`), and every other open
    ticket is judged by `_admit_run`. Nothing of this grants the caller a VM outside a placement.

    A run that asks for model access (ADR-2970) is judged against the access of its session with the operation's first
    ticket (`first_access`) and bound to the operation; from then on every poll must name the same models and limit
    (`same`, `409 id_conflict`), so neither a later ticket nor a changed poll widens it. A first ticket without model
    access binds as well: no later one adds it (`runplace.check_bound`). The vault items a run names are bound the same
    way, on the ticket itself (`hub.work_start.vault_items`), and such a run is placed on own devices of the task's
    organization only (`runplace.eligible_targets`, `org_only`)."""
    assert req.operation_id is not None
    runplace.served(now)  # a request of placed runs reached the hub: no lease lapses within one lease of a gap
    runplace.check_operation(
        db,
        req.operation_id,
        session_id=req.session_id,
        task_id=task.id,
        device=device,
        cpus=req.cpus,
        key=key,
        ask=req.ask(),
        items=req.vault,
    )
    need, disk_need = _run_sizes(req.cpus, run_classes(req.cpus, req.declared))
    row = ticket(db, RUN_TICKET_SQL, key)
    if row is None:
        if req.action != "poll":
            return {"state": "closed"}
        # a new ticket comes only through the judged path: `_unjudged_run` read the row, and `hub.work_start` keeps
        # every row (no DELETE grant)
        assert judge
        seq, row = first(db, req, key, RUN_TICKET_SQL, need=need, disk_need=disk_need, now=now)
        retry, created, judged = now, now, None
        if row is None and (refused := first_access(db, req, seq, now)) is not None:
            return refused
    if row is not None:
        seq, cpus, operation, closed, retry, created, judged, ask, items = row
        same(req, cpus=cpus, operation=operation, ask=runplace.ask_of(ask), items=items, closed=closed is not None)
        if closed is not None:
            runplace.settle_started(db, seq, now)
            return runplace.ended_outcome(db, seq, now) or {"state": "closed"}
        placed = _placed_run(db, seq, now)
        if placed is not None:
            return placed
    # no live attempt: whatever target the row still names (a lapsed attempt, on any device) is void
    db.execute(
        "UPDATE hub.work_start SET target=NULL,expires_at=%s,disk_mib=%s WHERE seq=%s", (now + LEASE, disk_need, seq)
    )
    other = _carried(db, req.operation_id, seq, now)
    if other is not None:
        # its retry time moves on, so it holds no turn of its device's other starts (`AHEAD`)
        db.execute("UPDATE hub.work_start SET retry_at=%s WHERE seq=%s", (now + RETRY, seq))
        return other
    if retry > now:
        return {"state": "unplaced", "reason": judged or PENDING}
    if not judge:
        raise _Judge  # due: judged under the placement lock, after `_unjudged_run`'s savepoint is rolled back
    failed, last_ended = runplace.failed_attempts(db, seq)
    # the backstop counts a wait without an attempt: from the end of the ticket's last attempt
    waiting_since = created if last_ended is None else max(created, last_ended)
    if failed >= runplace.RUN_ATTEMPTS:  # the hub decides how often a run is tried (rule E-76)
        return _end(db, seq, REFUSED, attempts(disk_need, req.cpus, failed), now)
    ahead = db.execute(AHEAD, (seq, device, now, now - RETRY, now, DISK)).fetchone()
    (result, reason), placed, figures = _admit_run(
        db, task, device, req, seq=seq, now=now, online=online, turn=ahead is not None, since=created
    )
    if placed is not None:
        db.execute("UPDATE hub.work_start SET retry_at=%s WHERE seq=%s", (now + RETRY, seq))
        return placed
    assert reason is not None  # `_admit_run` names a reason with every verdict but a placement
    # the caller's figures as the judgement read them, kept on the ticket with its reason (`HELD_SQL`); the needs are
    # those the ticket records, the largest of the classes the run may go to (`_run_sizes`)
    capacity, reserved = figures or (None, disk.NONE)
    found = held_back(
        reason, capacity, cpus=req.cpus, memory_mib=need, disk_mib=disk_need, reserved=reserved, anywhere=True
    )
    held = kept(found, now)
    if result == IMPOSSIBLE:
        return _end(db, seq, reason, impossible(None, disk_need, req.cpus), now, held=held)
    rollout, counted_from = _rollout(db, seq, waiting_since, now)
    if reason in BOUNDED and now - counted_from >= BACKSTOP:
        return _end(db, seq, reason, waited(None, disk_need, req.cpus, now - counted_from, reason), now, held=held)
    db.execute(
        f"UPDATE hub.work_start SET retry_at=%s,reason=%s,{COUNTED_SQL},{HELD_SQL} WHERE seq=%s",
        (now + RETRY, reason, counted(reason, counted_from, now), held, seq),
    )
    return {"state": "unplaced", "reason": reason, **rollout}


def first_access(db: room.Connection, req: Request, seq: int, now: datetime) -> dict[str, Any] | None:
    """The model access a run asks for with the ticket `seq`, which this transaction has just opened (`opened`), on the
    judged path and in `agent_hub.capacity.later` alike: the final answer that ends the ticket when the hub refuses it
    (`_model_refused`), else None, with the ask bound to the operation. An ask an earlier ticket bound stands: `opened`
    compared it with this one. The operation's opening lock is held until the commit, so no other ticket binds the
    operation meanwhile, and nothing here needs the placement lock or the audit lock. No statement for a run without an
    ask."""
    if req.model is None or req.operation_id is None or runrelay.bound(db, req.operation_id):
        return None
    refused = _model_refused(db, req, now)
    return None if refused is None else _end(db, seq, INELIGIBLE, refused, now)


def _model_refused(db: room.Connection, req: Request, now: datetime) -> dict[str, Any] | None:
    """The answer `impossible` with the reason `model` when the hub refuses the model access a new run ticket asks for
    (`runrelay.refusal`); else None, with the ask bound to the operation. No statement for a run without one."""
    if req.model is None:
        return None
    assert req.operation_id is not None
    settings = scheduler_settings.access()
    allowed = {} if settings is None else settings.catalog.allowed
    message = runrelay.refusal(db, req.session_id, req.model.models, allowed)
    if message is not None:
        return {"state": IMPOSSIBLE, "reason": MODEL, "message": message}
    runrelay.bind(db, req.operation_id, req.session_id, req.model.models, req.model.max_tokens, now=now)
    return None


def _placed_run(db: room.Connection, seq: int, now: datetime) -> dict[str, Any] | None:
    """The answer of an open run ticket whose start is placed (on any device, the caller's own included): its live
    attempt (settled at `now`: a lease that ran out, or a transfer that did not finish in `runplace.TRANSFER_WINDOW`,
    ends it, `runplace.settle`), or the attempt that ended after its start. None: no attempt lives, so the ticket is
    judged as any other. The ask renews the ticket's time for one attempt lease, the time a target has as well: until
    the target accepts the attempt the ticket's grant books it there (`runplace.ACCEPTED` gives it back), and the hub
    takes the source for gone only after that time lapsed (`runplace.source_gone`). A closed ticket answers in
    `_dispatch_run` itself."""
    attempt = runplace.live(db, seq)
    if attempt is not None and runplace.settle(db, attempt, now) is not None:
        db.execute("UPDATE hub.work_start SET expires_at=%s WHERE seq=%s", (now + runplace.ATTEMPT_LEASE, seq))
        return runplace.answer(attempt)
    return runplace.ended_outcome(db, seq, now)


def _answered_busy(db: room.Connection, session: UUID, now: datetime) -> bool:
    """The session's newest release was asked within `BUSY_HOLD` and its device answered it `busy`."""
    row = db.execute(
        "SELECT 1 FROM hub.session WHERE id=%s AND release_outcome='busy' AND release_requested_at > %s",
        (session, now - BUSY_HOLD),
    ).fetchone()
    return row is not None


def _ever_elsewhere(db: room.Connection, caller: str, candidates: list[Candidate], cpus: int, disk_need: int) -> bool:
    """Whether a start the caller's device can never hold may still go elsewhere one day: the caller announced the
    move of `capacity.move` (else no release of its session is ever asked, `room.for_moves`) and another candidate of
    the task, online or not, offers the size and could ever hold the disk (`disk.judge` not `NEVER`)."""
    if not announced(db, caller, CAPACITY_MOVE):
        return False
    others = [
        item.device_id
        for item in candidates
        if item.device_id != caller and disk.judge(item.capacity, disk_need) != disk.NEVER
    ]
    if not others:
        return False
    found = db.execute(
        f"SELECT 1 FROM hub.device d WHERE d.id = ANY(%s::uuid[]) AND {offered_sql('d', '%s::integer')} LIMIT 1",
        (others, cpus),
    ).fetchone()
    return found is not None


SEVERAL = (disk.CONTAINER_FREE, "memory_free_mib")
"""The capacity figures by which the hub knows a device's free room for several grants at once (module docstring,
"Several grants per device"): its measured disk, against which every grant since the measurement is reserved, and its
free RAM."""
SEVERAL_SQL = " AND ".join(f"d.capacity ? '{key}'" for key in SEVERAL)
"""`several` of the stored capacity of the device `d`, in a statement."""
OPEN_GRANT_SQL = "SELECT 1 FROM hub.work_start WHERE target=%s AND closed_at IS NULL AND expires_at>%s LIMIT 1"
"""Whether a device holds an open grant now (one probe of the index `work_start_granted`); the ticket judged now never
counts, its grant is void before it is judged."""


def several(capacity: Capacity) -> bool:
    """Whether the device may hold several open grants at once (`SEVERAL`, module docstring)."""
    return all(key in capacity.optional for key in SEVERAL)


def _offering(db: room.Connection, devices: list[str], cpus: int, now: datetime) -> set[str]:
    """The devices among `devices` that offer the size and may take a grant beside the grants open there: every device
    that holds none, and a device that may hold several (`SEVERAL_SQL`, module docstring "Several grants per device"),
    whose room for the start the caller judges with every grant counted - its disk by the reservations, its RAM by the
    bookings. A device without those figures holds one open grant at a time, as before."""
    if not devices:
        return set()
    offers = db.execute(
        "SELECT d.id::text FROM hub.device d WHERE d.id = ANY(%s::uuid[])"
        f" AND {offered_sql('d', '%s::integer')}"
        f" AND (({SEVERAL_SQL}) OR NOT EXISTS (SELECT 1 FROM hub.work_start w WHERE w.target=d.id"
        " AND w.closed_at IS NULL AND w.expires_at > %s))",
        (devices, cpus, now),
    ).fetchall()
    return {row[0] for row in offers}


def _beside(
    db: room.Connection,
    device: str,
    capacity: Capacity,
    *,
    need: int,
    local: disk.Fit,
    now: datetime,
    reserved: disk.Reserved,
) -> bool:
    """Whether the caller's own device takes this start beside the grants open there now (module docstring, "Several
    grants per device"): always without an open grant - its runner's physical check decides, as before -, and beside
    one only where the disk fits now with every grant counted (`local`, judged with the reservations) and the reported
    RAM covers the start, everything booked there (`room.booked_many`, which holds the open grants) and the RAM of the
    live image builds placed there that the report does not show yet (`reserved`, the caller's reservations this
    judgement read after the placement lock), by the RAM test of every other device (`room.covers`, `room.has_room`).
    A device that may not hold several grants never comes here with one open (`_offering`). Its statements only on a
    device that may hold several: one probe, and only when a grant is open the bookings in a fixed number of
    statements however many moves book the device (`room.booked_many`: the moves, their tasks' needs in one batch, the
    open grants, the unstarted children; `room.booked_mib` reads each moving task's need on its own, ADR-1191); the
    reservations are those the disk was judged with, read no second time."""
    if not several(capacity) or db.execute(OPEN_GRANT_SQL, (device, now)).fetchone() is None:
        return True
    if local != disk.FITS:
        return False  # the ready agent pool's disk is given back for one start at a time (`GRANT_YIELD`)
    return room.covers(capacity, reserved, need, room.booked_many(db, [device], now)[device])


class Held(Exception):
    """Another transaction holds the placement lock or a row this start needs (its task, its session, its ticket):
    nothing is decided, the caller's savepoint is rolled back, and the start is judged later
    (`agent_hub.capacity.later`)."""


class Ended(Held):
    """`Held` of a request without the placement lock whose unlocked read of the ticket is no answer while a row is
    held: the session or its task is over (`over`), so a grant or a placement it names is void; the task's or the
    session's row is held, perhaps by the stop of the session, so nobody knows whether a live grant or placement still
    has its session; a live grant, which only the holder of the ticket's row may renew; or a placement to be settled
    under that row, because its lease or its transfer window ran out or its ticket is closed (`_unjudged`). The request
    answers that its ticket waits, and the worker ends, renews or settles it (`dispatch`)."""


EXISTS_SQL = "SELECT 1 FROM hub.work_start WHERE session_id=%s AND ticket=%s AND caller=%s AND kind=%s"


def ticket(db: room.Connection, sql: str, key: tuple[Any, ...]) -> tuple[Any, ...] | None:
    """The row of the ticket `key` by its reader's own `sql`, which locks it `SKIP LOCKED`; None when there is no such
    ticket, `Held` while another transaction holds its row (a second statement, only when the first found none)."""
    row = db.execute(sql, key).fetchone()
    if row is None and db.execute(EXISTS_SQL, key).fetchone() is not None:
        raise Held
    return row


def same(
    req: Request,
    *,
    cpus: int,
    memory: int | None = None,
    operation: UUID | None = None,
    need: int | None = None,
    ask: runplace.Ask | None = None,
    items: list[UUID] | None = None,
    closed: bool = False,
) -> None:
    """Refuse a request that names another start than its ticket, with the same errors on the judged path and before a
    ticket read without its row's lock answers it: `id_conflict` for a run of another operation, other cores, another
    model access or other vault items, `request_invalid` for other cores and, for the kind `ci`, another RAM. The RAM of
    a ticket of the kind `work` may be that of another class because the hub placed it (`_foreign`), so it refuses
    nothing.

    `ask`: the model access bound to the ticket's operation, read by the statement that read the ticket
    (`runplace.ASK_SQL`): the transaction that opens a ticket binds its ask too (`first_access`), so a read that shows
    the ticket shows it. An open ticket without one was opened by a poll that asked for none, so it gets none later. A
    `closed` one may be the ticket whose ask the hub refused, which bound nothing: it answers what became of it.

    `items`: the vault items the ticket named with its first poll. A ticket without them may have been opened by a
    runner that did not name them yet and goes on with it after its update: it is answered and stays without them, so
    its target opens none (`runplace.opens_item`)."""
    if req.kind == "run" and (
        cpus != req.cpus
        or operation is None
        or str(operation) != str(req.operation_id)
        or (ask != req.ask() and not (closed and ask is None))
        or (items is not None and items != req.vault)
    ):
        raise HubError("id_conflict")
    if cpus != req.cpus or (req.kind == "ci" and memory != need):
        raise HubError("request_invalid")


TICKET_LOCK = 2805_0001
"""The advisory lock class of a ticket that is being opened (`opened`): its second key is the hash of the ticket's key,
and that of its operation for a run."""
OPENING_SQL = (
    "SELECT bool_and(pg_catalog.pg_try_advisory_xact_lock(%s, hashtext(opening))) FROM unnest(%s::text[]) AS opening"
)
"""Tries every lock of a new ticket (`TICKET_LOCK`) and never waits."""
OPEN_SQL = (
    "INSERT INTO hub.work_start(session_id,ticket,caller,kind,cpus,memory_mib,disk_mib,created_at,expires_at,"
    "retry_at,operation_id,reason,vault_items) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
    " ON CONFLICT (session_id,ticket,caller,kind) DO NOTHING RETURNING seq"
)
"""A new ticket, due at once."""


def _opening(key: tuple[Any, ...]) -> str:
    """The name of the ticket `key` under `TICKET_LOCK`."""
    return ":".join(str(part) for part in key)


def opened(
    db: room.Connection,
    req: Request,
    key: tuple[Any, ...],
    *,
    need: int,
    disk_need: int,
    now: datetime,
    reason: str | None = None,
) -> int | None:
    """Write the row of the new ticket `key` and return its `seq`, or None when the ticket is there, or another request
    is opening it, or another ticket of the same run operation, right now.

    The first polls of one ticket, and the first tickets of one operation, may arrive at once, and only a judged one
    holds the placement lock (`agent_hub.capacity.later`). Each opener holds the ticket's lock, and its operation's,
    until its commit, so the insert never waits for the row another opener has not committed and never violates the
    unique key. The insert would also wait for a transaction that has written the row of a ticket that is there, such
    as a judgement, so the ticket is looked for first, by an unlocked read under the ticket's lock: it sees the row of
    every opener before. With the operation's lock held no other ticket can bind the operation, so the check before the
    insert (`runplace.check_bound`, a statement of its own that sees every ticket committed until then) holds until the
    commit: of two tickets with different cores, another model access or other vault items the second is
    `409 id_conflict`. Who opens a run's ticket binds its model access next (`first_access`)."""
    names = [_opening(key)]
    if req.operation_id is not None:
        names.append(str(req.operation_id))
    free = db.execute(OPENING_SQL, (TICKET_LOCK, names)).fetchone()
    if free is None or not free[0] or db.execute(EXISTS_SQL, key).fetchone() is not None:
        return None
    if req.operation_id is not None:
        runplace.check_bound(
            db,
            req.operation_id,
            session_id=req.session_id,
            cpus=req.cpus,
            key=key,
            ask=req.ask(),
            items=req.vault,
        )
    row = db.execute(
        OPEN_SQL, (*key, req.cpus, need, disk_need, now, now + LEASE, now, req.operation_id, reason, req.vault)
    ).fetchone()
    return None if row is None else int(row[0])


def first(
    db: room.Connection,
    req: Request,
    key: tuple[Any, ...],
    ticket_sql: str,
    *,
    need: int,
    disk_need: int,
    now: datetime,
) -> tuple[int, tuple[Any, ...] | None]:
    """A judgement found no row of its ticket: open it (`opened`), or read the row another request opened meanwhile with
    the caller's own `ticket_sql` (`seq` first), which the caller checks like every ticket that is there. Returns the
    ticket's `seq` and that row, None for the ticket opened here. `Held` while the other request has not committed yet:
    the worker of `agent_hub.capacity.later` judges the ticket once it did. Only a request comes here without a row,
    never that worker (`there`)."""
    seq = opened(db, req, key, need=need, disk_need=disk_need, now=now)
    if seq is not None:
        return seq, None
    row = ticket(db, ticket_sql, key)
    if row is None:
        raise Held
    return int(row[0]), row


def over(kind: str, *, state: str, task_state: str) -> bool:
    """Whether the session or its task ended for a start of this kind, so its ticket is closed. No other state of the
    session closes it, because the hub may hold an old one (module docstring); a CI check needs its task alone."""
    return task_state == "closed" or (kind != "ci" and state in runplace.SESSION_ENDED)


def _none_opens(db: room.Connection, key: tuple[Any, ...]) -> None:
    """After a look that found no ticket `key`: `Held` while another request is opening it (`opened`), whose row no
    read shows before its commit. Else no request opens it until this transaction ends, so a second look tells for
    certain whether the ticket is there."""
    if db.execute(OPENING_SQL, (TICKET_LOCK, [_opening(key)])).fetchone() != (True,):
        raise Held


def there(db: room.Connection, key: tuple[Any, ...]) -> bool:
    """Whether the ticket `key` has a row, for the hub's worker, which never opens one (`agent_hub.capacity.later`);
    `Held` while another request is opening it. `hub.work_start` keeps every row, so a ticket that is there stays."""
    if db.execute(EXISTS_SQL, key).fetchone() is not None:
        return True
    _none_opens(db, key)
    return db.execute(EXISTS_SQL, key).fetchone() is not None


CLOSING_SQL = (
    "SELECT seq, operation_id, vault_items FROM hub.work_start"
    " WHERE session_id=%s AND ticket=%s AND caller=%s AND kind=%s FOR UPDATE SKIP LOCKED"
)


def _closing(db: room.Connection, key: tuple[Any, ...]) -> tuple[Any, ...] | None:
    """The `seq`, the operation and the vault items of the ticket `key`, its row taken by a statement of its own, so
    the statements after it see all that the last holder of the row wrote; None when there is no such ticket. `Held`
    while another transaction holds the row or is opening the ticket (`opened`) and may grant it before its commit."""
    row = ticket(db, CLOSING_SQL, key)
    if row is None:
        _none_opens(db, key)
        row = ticket(db, CLOSING_SQL, key)  # opened and committed since the first look
    return row


def _bound(
    key: tuple[Any, ...],
    bound: UUID | None,
    held: list[UUID] | None,
    *,
    operation: UUID | None,
    items: list[UUID] | None,
) -> None:
    """`409 id_conflict` when the run ticket `key` is bound to another operation (`bound`) than the one its `close`
    names, or named other vault items (`held`) than it (`items`). A `close` that names none is taken: a runner that
    gives a run up after its restart names only the start (`agent_runner.runplace.source.start_of`), and a refusal
    would leave the attempt running. So is one that names items its ticket does not have, as in `same`."""
    if key[3] == "run" and (
        operation is None or str(bound) != str(operation) or (held is not None and items is not None and held != items)
    ):
        raise HubError("id_conflict")


CLOSED_SQL = (
    "SELECT operation_id, vault_items, closed_at IS NOT NULL FROM hub.work_start"
    " WHERE session_id=%s AND ticket=%s AND caller=%s AND kind=%s"
)
"""What a `close` reads before it takes the ticket's row: the operation and the vault items it is bound to and whether
it is closed."""


def _close(
    db: room.Connection,
    key: tuple[Any, ...],
    now: datetime,
    *,
    operation: UUID | None = None,
    items: list[UUID] | None = None,
) -> dict[str, Any]:
    """End the caller's own open ticket `key` (session, ticket, caller, kind) and its grant; a run ticket only with the
    operation it is bound to and never with other vault items (`409 id_conflict` otherwise, `_bound`). A ticket of the
    kind `work` also ends its placement that has not started (`work.close`), whether the switch `work_vm_anywhere` is on
    or off, so a placement made while it was on is never left live behind a closed ticket. It never waits: `Held` while
    another transaction judges, reports or opens the ticket (`_closing`), and nothing is written then.

    Both are checked on the locked row, before anything is written: another operation's first poll may commit right
    before the lock. The read without a lock before it refuses a wrong `close` also while the row is held, so it is
    never left to the worker, where it would take the place of the ticket's own poll (`later.queue`); a ticket's
    operation and vault items never change, so what it reads holds.

    The same read ends a repeated `close` of a ticket that is closed already (every `impossible` closes its ticket, and
    the runner closes it again): it never opens again, so nothing is left to write, and a row lock alone would make the
    commit wait for the disk. A placement that started under it ends by the VM's release (`work.close`). Not for the
    kind `run`: a closed run ticket may still have its running attempt, which this `close` ends."""
    seen = db.execute(CLOSED_SQL, key).fetchone()
    if seen is not None:
        _bound(key, seen[0], seen[1], operation=operation, items=items)
        if seen[2] and key[3] != "run":
            return {"state": "closed"}
    row = _closing(db, key)
    if row is None:
        return {"state": "closed"}
    seq, bound, held = row
    _bound(key, bound, held, operation=operation, items=items)
    if key[3] == "work":
        work.close(db, seq, now)
        return {"state": "closed"}
    db.execute("UPDATE hub.work_start SET closed_at=%s,target=NULL WHERE seq=%s AND closed_at IS NULL", (now, seq))
    if key[3] == "run":  # a closed run ticket ends its live attempt: the target stops once its orders drop it
        db.execute(
            "UPDATE hub.run_placement SET state='cancelled',reason='operation_ended',ended_at=%s WHERE work_start=%s"
            " AND state IN ('placed','accepted','running')",
            (now, seq),
        )
    return {"state": "closed"}


def close_ended(
    db: room.Connection,
    key: tuple[Any, ...],
    now: datetime,
    *,
    operation: UUID | None = None,
    items: list[UUID] | None = None,
) -> dict[str, Any]:
    """`_close` of a poll without the placement lock whose session or task is over; `Ended` for its `Held`."""
    try:
        return _close(db, key, now, operation=operation, items=items)
    except Held as met:
        raise Ended from met


def close_or_leave(
    db: room.Connection, req: Request, key: tuple[Any, ...], now: datetime, *, leave: bool = True
) -> dict[str, Any]:
    """`_close` for a request: while another transaction holds the ticket, the answer that it still waits, with
    `poll_after_ms`, and the hub's worker goes on with the request after that answer (`agent_hub.capacity.later`).
    `leave` False (the worker itself): `Held`."""
    from agent_hub.capacity import later  # noqa: PLC0415 - later calls this module for its judgement

    try:
        return _close(db, key, now, operation=req.operation_id, items=req.vault)
    except Held:
        if not leave:
            raise
    return later.waits(req)


def _started(db: room.Connection, seq: int, now: datetime) -> dict[str, Any]:
    """The answer of the closed ticket `seq` whose VM started on a placement, its live placement settled under the
    ticket's row first (`work.closed_poll`); `Ended` while a report or a cancel holds that row: the next poll reads how
    the placement stands."""
    with db.transaction():
        row = db.execute("SELECT 1 FROM hub.work_start WHERE seq=%s FOR UPDATE SKIP LOCKED", (seq,)).fetchone()
        if row is None:
            raise Ended
        return work.closed_poll(db, seq, now)


def _close_unready(
    db: room.Connection, req: Request, key: tuple[Any, ...], now: datetime, *, leave: bool
) -> dict[str, Any]:
    """A poll that names `unready` where no other device may take the start either (`work_vm_anywhere` off, or a caller
    without `work.placed`): it ends the ticket as a `close` does, so no ticket opens, no grant is given and the runner
    refuses with its own reason. But a ticket whose VM started on a placement while the switch was on answers that
    placement, as every poll of a closed ticket does (`_unjudged`): the VM runs on and its session keeps it. Read after
    the close, so a VM that starts right before it is not missed."""
    from agent_hub.capacity import later  # noqa: PLC0415 - later calls this module for its judgement

    closed = close_or_leave(db, req, key, now, leave=leave)
    if later.POLL_AFTER in closed:
        return closed
    peek = db.execute(PEEK_SQL, (now, now, *key)).fetchone()
    if peek is None:
        return closed
    *_head, seq, _memory, _placed, started, _cpus = peek
    if not started:
        return closed
    try:
        return _started(db, seq, now)
    except Ended:
        if not leave:
            raise
    return later.waits(req)


AWAITS_SCOPE_SQL = (
    "UPDATE hub.work_start SET expires_at = GREATEST(expires_at, %s) WHERE seq = (SELECT seq FROM hub.work_start"
    " WHERE session_id=%s AND ticket=%s AND caller=%s AND kind=%s AND closed_at IS NULL AND target IS NULL"
    " FOR UPDATE SKIP LOCKED)"
)
"""The open ticket without a grant of a poll that waits for its scope keeps its time (`_awaits_scope`): one statement by
the ticket's unique key, nothing where the ticket is not there, holds a grant or another transaction holds its row."""


def _awaits_scope(db: room.Connection, device: UUID, req: Request, now: datetime, *, task_id: UUID) -> dict[str, Any]:
    """A poll of the kind `work` that names `unready` and no `scope`, of a caller that takes part in placements
    (`work.anywhere`): a runner of `KEPT_DISK_VERSION` or newer whose device state did not carry `work_start_scope` for
    this one request (it was read before the hub came with it, or the hub refused the field and the request was sent
    once more without it). Such a start is never placed and never judged here, since a placement needs the scope and
    its own device can start nothing now; it is not closed either: it waits until a poll of the ticket names the scope,
    bounded by the runner's own queue limit, after which the runner closes it. A ticket the hub placed already is
    answered as every poll of a placed ticket that places nothing (`work.unjudged`: its placement, renewed); every open
    one without a grant keeps its time (`AWAITS_SCOPE_SQL`), as every poll renews it; a new one opens no row, so a poll
    naming the scope opens it. `waiting` otherwise, without `poll_after_ms`: no judgement follows. A caller below the
    version, or any caller while `work_vm_anywhere` is off, keeps the answer of `_close_unready`."""
    try:
        answer = work.unjudged(db, device, req, now, task_id=task_id)
    except Ended:
        answer = None  # its placement is settled by the next poll, which names the scope or reads it again
    db.execute(AWAITS_SCOPE_SQL, (now + LEASE, req.session_id, req.ticket, device, req.kind))
    return {"state": "waiting"} if answer is None else answer


def _unready(
    db: room.Connection,
    device: UUID,
    req: Request,
    key: tuple[Any, ...],
    now: datetime,
    *,
    task_id: UUID,
    switches: Switches | None,
    leave: bool,
) -> dict[str, Any]:
    """The answer to a poll that names `unready` and is not placed (`dispatch`): an eligible caller that named no scope
    this once (stale device state, or a hub that refused the field for this request) waits, unplaced and unjudged, for a
    poll that names it (`_awaits_scope`); every other one is answered by `_close_unready`."""
    if req.kind == "work" and req.scope is None and work.anywhere(db, switches, device):
        return _awaits_scope(db, device, req, now, task_id=task_id)
    return _close_unready(db, req, key, now, leave=leave)


TEST_RUNNING = (
    "SELECT 1 FROM hub.operation WHERE task_id=%s AND session_id=%s AND device_id=%s AND type='test.run'"
    " AND state IN ('accepted','executing') LIMIT 1"
)
"""Whether the session has a `test.run` its device may start a test VM for: the states of `runplace.LIVE_OPERATION`,
as literals so the partial index of the running operations of a task (`operation_task_running`) serves it."""


def _test_running(db: room.Connection, device: UUID, req: Request, task_id: UUID) -> bool:
    """A start of the kind `work` may be the test VM of a `test.run` on the session's own device, which the one-core
    rule does not cap (module docstring). Read only for a start above the cap; every other start runs no statement
    more."""
    return db.execute(TEST_RUNNING, (task_id, req.session_id, device)).fetchone() is not None


TEST_VM_SCOPE = "run"
"""The scope a source names for the test VM of one `test.run` (`Request.scope`)."""


def _exempt(db: room.Connection, device: UUID, req: Request, task_id: UUID) -> bool:
    """Whether a start of the kind `work` above the cap is the test VM of a `test.run` (module docstring, "The one-core
    rule"): the session's `test.run` runs (`_test_running`) and its source names it the test VM (`Request.scope` `run`)
    or names no scope. A start named another scope is an ordinary work VM. A start without a scope - of a runner below
    `KEPT_DISK_VERSION`, or of a newer one that holds the device state of another hub version - is judged by
    `_test_running` alone, as before, and is never placed (`dispatch`): its own device holds every ordinary start to
    the cap at each try (`agent_runner.workvm.manager.WorkVms._obtain`). One statement, read only for a start above the
    cap."""
    if req.scope is not None and req.scope != TEST_VM_SCOPE:
        return False
    return _test_running(db, device, req, task_id)


def _spare(
    db: room.Connection, device: UUID, req: Request, task_id: UUID, *, now: datetime, online: int, since: datetime
) -> dict[str, share.Room]:
    """The room the test VM of a `test.run` has to leave free for the measuring runs, by device
    (`agent_hub.measuring.share.kept`), while its ticket waits since `since`; none for every other start. A start
    without a scope is asked for its `test.run` only while a device is kept."""
    if req.kind != "work" or req.scope not in (None, TEST_VM_SCOPE):
        return {}
    found = share.kept(db, now, online, since=since)
    return found if found and _exempt(db, device, req, task_id) else {}


def _owner(db: room.Connection, device: UUID, req: Request) -> tuple[UUID, str | None]:
    """The task of the authenticated session and the caller's VM class, read without a lock (module docstring, "Lock
    order"); `403 forbidden` for a session the caller may not start work for."""
    owner = db.execute(
        "SELECT s.task_id, d.vm_class FROM hub.session s JOIN hub.device d ON d.id=%s"
        " WHERE s.id=%s AND (s.device_id=d.id OR (%s AND EXISTS"
        " (SELECT 1 FROM hub.pr_link l WHERE l.session_id=s.id AND l.task_id=s.task_id)"
        " AND EXISTS (SELECT 1 FROM hub.wg_device a WHERE a.device_id=d.id"
        " AND a.wg_id=s.wg_id AND a.unassigned_seq IS NULL)))",
        (device, req.session_id, req.kind == "ci"),
    ).fetchone()
    if owner is None:
        raise HubError("forbidden")
    return owner[0], owner[1]


def _lock_owner(db: room.Connection, device: UUID, req: Request, task_id: UUID) -> tuple[TaskRow, Any]:
    """The task, then the session, each `SKIP LOCKED`, with and without the placement lock (module docstring, "Lock
    order"): `Held` while another writer holds either, so no start waits for a row, and while they are held here no
    stop of the session and no close of the task commits."""
    found = db.execute(
        "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id=%s"
        " FOR NO KEY UPDATE SKIP LOCKED",
        (task_id,),
    ).fetchone()
    if found is None:
        raise Held  # the session's task exists (its foreign key): another writer holds it
    task = TaskRow(*found)
    session = db.execute(
        f"SELECT s.task_id,s.state,t.state,s.depth,t.moved_at,{marks.OPEN_SQL} FROM hub.session s"
        " JOIN hub.task t ON t.id=s.task_id WHERE s.id=%s AND s.task_id=%s AND (s.device_id=%s OR %s)"
        " FOR NO KEY UPDATE OF s SKIP LOCKED",
        (req.session_id, task.id, device, req.kind == "ci"),
    ).fetchone()
    if session is None:
        raise Held  # `_owner` found it under the same conditions: another writer holds it or changed it right now
    return task, session


_LIVE_PLACEMENT = "IN ('placed', 'accepted', 'running')"
PEEK_SQL = (
    f"SELECT w.closed_at, w.target IS NOT NULL AND w.target = w.caller AND w.expires_at > %s, w.retry_at <= %s,"
    f" {marks.OPEN_SQL}, w.seq, w.memory_mib, (w.target IS NOT NULL AND w.target <> w.caller)"
    f" OR EXISTS (SELECT 1 FROM hub.work_placement p WHERE p.work_start = w.seq AND p.state {_LIVE_PLACEMENT}),"
    " w.closed_at IS NOT NULL AND EXISTS (SELECT 1 FROM hub.work_placement p WHERE p.work_start = w.seq"
    " AND p.started_at IS NOT NULL), w.cpus"
    " FROM hub.work_start w JOIN hub.session s ON s.id = w.session_id"
    " WHERE w.session_id=%s AND w.ticket=%s AND w.caller=%s AND w.kind=%s"
)
"""The unlocked read of `_unjudged`: one statement by the ticket's unique key. Besides its state it tells whether the
ticket carries a placement of ML-18 (`placed`: a grant on another device than the caller, or a live placement by
`work_placement_live`) and whether its VM started on one (`work_placement_ticket`); both are false for every ticket the
hub never placed, and a kind other than `work` is never placed."""
TICKET_SQL = (
    "SELECT seq,cpus,memory_mib,kind,target,granted_at,closed_at,expires_at,retry_at,created_at,yield_pool,"
    f" EXISTS (SELECT 1 FROM hub.work_placement p WHERE p.work_start = seq AND p.state {_LIVE_PLACEMENT})"
    " FROM hub.work_start WHERE session_id=%s AND ticket=%s AND caller=%s AND kind=%s FOR UPDATE SKIP LOCKED"
)
"""The ticket under its row lock (read by `ticket`), with whether it has a live placement (`work_placement_live`, one
probe)."""


def _need(req: Request, vm_class: str | None) -> int | None:
    """The RAM of the start in the caller's class; None for a size the class does not offer (`request_invalid`)."""
    if vm_class is None or vm_class not in CLASSES or req.cpus not in CLASSES[vm_class].cpus:
        return None
    return memory_mib(req.cpus, vm_class)


def _foreign(
    req: Request, device: UUID, *, target: UUID | None, memory: int, need: int | None, live_placement: bool
) -> bool:
    """Whether a ticket on the path of today's answers carries what the hub placed while `work_vm_anywhere` was on
    (module docstring, "Room elsewhere"): a grant on another device than its caller, a live placement, or the size of
    another class. Such a grant is never the caller's own and its size is no request of the caller's: the ticket is
    judged anew in the caller's class, its live placement withdrawn (`work.withdraw`). Only the kind `work` is ever
    placed; for any other kind a size that differs stays `request_invalid`."""
    return req.kind == "work" and ((target is not None and target != device) or live_placement or memory != need)


PLACED_SQL = "SELECT 1 FROM hub.work_placement WHERE work_start=%s LIMIT 1"
"""Whether the hub ever placed the ticket (`_unoffered_placed`; one probe of `work_placement_ticket`)."""


def _unoffered_placed(
    db: room.Connection, device: UUID, req: Request, now: datetime, key: tuple[Any, ...]
) -> dict[str, Any] | None:
    """A ticket of the kind `work` whose size the caller's class does not offer, on the judged path of today's answers
    (`dispatch`): when the hub placed it while `work_vm_anywhere` was on, it is settled, not refused - its unstarted
    placement is withdrawn (`work.withdraw`: its target deletes the VM), its grant goes back and the ticket ends with
    the final answer `impossible` (reason `disk`), since no device of its session may hold that size without the switch.
    None for every other ticket, and for a poll of another size than the ticket's: `request_invalid` as before.
    The evidence that the hub placed it is any placement of the ticket (`PLACED_SQL`), live or ended: the job
    `workplace.switched_off` ends the unstarted placement of a silent source and leaves its ticket open, and a refusal
    or a lapsed lease ends one as well, so the source's late poll finds only the ended row, which the hub keeps (E-66).
    This takes the ticket's row alone (`TICKET_SQL`): the judged path holds the task's and the session's rows,
    `later.left` neither."""
    if req.kind != "work":
        return None
    row = ticket(db, TICKET_SQL, key)
    if row is None:
        return None
    seq, cpus, *_rest, closed, _expires, _retry, _created, _yielding, live_placement = row
    if closed is not None or cpus != req.cpus:
        return None
    if live_placement:
        work.withdraw(db, seq, now)
    elif db.execute(PLACED_SQL, (seq,)).fetchone() is None:
        return None
    db.execute("UPDATE hub.work_start SET target=NULL,granted_at=NULL WHERE seq=%s", (seq,))
    answer = impossible(source_max(db, device), work.sizes(req.cpus)[1], req.cpus)
    return _end(db, seq, DISK, answer, now)


class _Judge(Exception):
    """The ticket must be judged after all (its retry time passed and its task is not held): `_unjudged` rolls its
    savepoint back, and the request leaves the judgement to the worker (`agent_hub.capacity.later`)."""


def _unjudged(  # noqa: PLR0911 - a new, closed, placed, due and held ticket answer apart
    db: room.Connection, device: UUID, req: Request, now: datetime, *, task_id: UUID, vm_class: str | None
) -> dict[str, Any] | None:
    """The answer to a poll that grants nothing and judges nothing, without the placement lock (module docstring,
    "Without the placement lock"), or None when the ticket is to be judged: a new ticket, a refusal, or a ticket
    without a live grant whose retry time has passed. The rows are taken in the order and with the `SKIP LOCKED` of the
    judged path; while another transaction holds one of them the unlocked read answers a wait or a move, once the
    request names the ticket's size (`same`); `Ended` for a live grant, which this poll cannot renew then, when the
    session is over, or for a closed ticket with a placement to settle. The branches are those of `dispatch` after
    the lock, so the answer is the one the judged path would give - except for a closed ticket, which answers `closed`
    before the size and session checks (it is final either way). A ticket of kind `run` has its own form
    (`_unjudged_run`, ADR-1776): its size, grant and attempt follow its target."""
    key = (req.session_id, req.ticket, device, req.kind)
    if req.action != "poll" or req.kind == "run":
        return None
    peek = db.execute(PEEK_SQL, (now, now, *key)).fetchone()
    if peek is None:
        return None  # a new ticket is to be judged
    closed, live, due, held, seq, memory, placed, started, cpus = peek
    if closed is not None:
        # a closed ticket never opens again; one whose VM started on a placement answers it, its live placement settled
        # under the ticket's row first (`_started`: a running VM on a silent target ends `lost`)
        return _started(db, seq, now) if started else {"state": "closed"}
    if req.kind == "work" and (placed or memory != _need(req, vm_class)):
        # a ticket the hub placed while `work_vm_anywhere` was on, now on this path (module docstring, "Room
        # elsewhere"): its grant and its size are not the caller's own, so it is judged anew under the placement lock
        return None
    if due and not live and not held:
        # due by the unlocked read: to be judged, without taking its rows first; the judged path reads them all
        # again under the placement lock, so a change since this read is decided there
        return None
    # whether it is due depends on its task's release mark as well (a held ticket answers `moving` whatever its retry
    # time, and the backstop ends it there): decided under the row locks, handed to the judged path when it is due
    try:
        with db.transaction():
            return _unjudged_locked(db, device, req, now, task_id=task_id, vm_class=vm_class, key=key)
    except _Judge:
        return None
    except Ended:
        raise
    except Held as met:
        same(req, cpus=cpus, memory=memory, need=_need(req, vm_class))
        if live and not held:
            # never a grant without its renewal, which could end during the runner's physical check, nor one of a
            # session whose stop may hold the row
            raise Ended from met
        # the ticket is judged or refused right now: that it waited or moved before is harmless, its next poll reads on
        return {"state": "moving" if held else "waiting"}


def _unjudged_locked(
    db: room.Connection,
    device: UUID,
    req: Request,
    now: datetime,
    *,
    task_id: UUID,
    vm_class: str | None,
    key: tuple[Any, ...],
) -> dict[str, Any]:
    """`_unjudged` inside its savepoint, with the task, session and ticket rows taken; `_Judge` when the ticket must be
    judged after all."""
    _task, session = _lock_owner(db, device, req, task_id)
    _task_id, state, task_state, _depth, _moved, held = session
    if over(req.kind, state=state, task_state=task_state):
        return close_ended(db, key, now)
    if vm_class is None or vm_class not in CLASSES or req.cpus not in CLASSES[vm_class].cpus:
        raise HubError("request_invalid")
    need = memory_mib(req.cpus, vm_class)
    disk_need = disk.need_mib(req.cpus, vm_class)
    row = ticket(db, TICKET_SQL, key)
    assert row is not None  # the unlocked read found it, and `hub.work_start` keeps its rows
    seq, cpus, memory, kind, target, _granted, closed, expires, retry, created, yielding, live_placement = row
    if (cpus, kind) != (req.cpus, req.kind) or (memory != need and req.kind != "work"):
        raise HubError("request_invalid")
    if closed is not None:
        return {"state": "closed"}
    if _foreign(req, device, target=target, memory=memory, need=need, live_placement=live_placement):
        raise _Judge  # placed by the hub meanwhile: judged anew under the lock, as the unlocked read would have
    if target is not None and not held and expires > now:
        db.execute("UPDATE hub.work_start SET expires_at=%s WHERE seq=%s", (now + LEASE, seq))
        return {"state": GRANT_YIELD if yielding else "grant"}
    if not held and retry <= now:
        # due after all (another request of the ticket changed it since the unlocked read): judged under the lock
        raise _Judge
    # as in the judged path: a grant it held is void, and so is its time (`disk.reservations` counts a grant by it)
    db.execute(
        "UPDATE hub.work_start SET target=NULL,granted_at=NULL,expires_at=%s,disk_mib=%s WHERE seq=%s",
        (now + LEASE, disk_need, seq),
    )
    if held:
        return _held_move(db, device, req, seq=seq, created=created, disk_need=disk_need, now=now)
    return {"state": "waiting"}


def _held_move(
    db: room.Connection,
    device: UUID,
    req: Request,
    *,
    seq: int,
    created: datetime,
    disk_need: int,
    now: datetime,
) -> dict[str, Any]:
    """The answer to a ticket whose task's release is still open: `moving`, with `rollout` like every wait, until the
    backstop ends it. The caller holds the ticket's row."""
    rollout, counted_from = _rollout(db, seq, created, now)
    if now - counted_from >= BACKSTOP:
        answer = waited(source_max(db, device), disk_need, req.cpus, now - counted_from, MOVING)
        return _end(db, seq, MOVING, answer, now, told=True)
    db.execute(
        f"UPDATE hub.work_start SET retry_at=%s,reason=%s,{KEPT_SQL},{COUNTED_SQL} WHERE seq=%s",
        (now + RETRY, MOVING, MOVING, counted_from, seq),
    )
    return {"state": "moving", **rollout}


RUN_PEEK = (
    "SELECT w.closed_at IS NOT NULL, w.retry_at > %s, EXISTS (SELECT 1 FROM hub.run_placement p"
    " WHERE p.work_start = w.seq AND p.state IN ('placed','accepted','running')), w.seq, w.reason, w.cpus,"
    f" w.operation_id, {runplace.ASK_SQL}, w.vault_items, {runplace.CARRIED_SQL}"
    " FROM hub.work_start w WHERE w.session_id=%s AND w.ticket=%s AND w.caller=%s AND w.kind=%s"
)
"""The unlocked read of a run ticket (`_unjudged_run`): closed, before its retry time, with a live attempt (the
primary key and the unique index `run_placement_live`), what binds the ticket (`same`), and whether another ticket
carries its operation."""


def _unjudged_run(  # noqa: PLR0911 - a new, due, ended, answered and held ticket answer apart
    db: room.Connection, device: UUID, req: Request, now: datetime, online: int, *, task_id: UUID
) -> dict[str, Any] | None:
    """The answer to a poll of a run ticket that places nothing, without the placement lock (module docstring,
    "Without the placement lock", ADR-1776), or None when it is to be judged. A closed ticket answers its attempt, a
    ticket with a live attempt that attempt (its lease settled, its ticket's time renewed), one whose operation another
    ticket carries that one's attempt (`_carried`), a ticket before its retry time its wait: none of them grants or
    places, as the report and the cancel of an attempt write its rows without that lock. A new ticket, and every other
    open one whose retry time has passed, go to the judged path (`_dispatch_run` under the lock); one that became due
    after the unlocked read is handed over the same way, after the savepoint is rolled back. While another
    transaction holds the ticket's row (a report, a judgement) its attempt is answered as an unlocked read finds it,
    under the task's and the session's rows and only to a request of the ticket's own operation, cores,
    model access and vault items (`same`); `Ended` when the session is over then, the attempt is over and waits
    to be settled (`runplace.overdue`), or one of those two rows is held as well and the attempt lives."""
    if req.action != "poll":
        return None
    key = (req.session_id, req.ticket, device, req.kind)
    peek = db.execute(RUN_PEEK, (now, *key)).fetchone()
    if peek is None:
        return None  # a new ticket is to be judged
    closed, early, live, seq, reason, cpus, operation, ask, items, carried = peek
    if not (closed or early or live or carried):
        return None  # due without an attempt of its operation by the unlocked read: to be judged

    def unlocked(met: Held, *, owned: bool) -> dict[str, Any]:
        """The ticket as an unlocked read finds it; `owned`: this transaction holds the task and the session."""
        same(req, cpus=cpus, operation=operation, ask=runplace.ask_of(ask), items=items, closed=closed)
        attempt = runplace.live(db, seq, locked=False)
        if attempt is not None and (not owned or runplace.overdue(attempt, now) is not None):
            raise Ended from met
        found = runplace.ended_outcome(db, seq, now) if attempt is None else runplace.answer(attempt)
        return found or ({"state": "closed"} if closed else {"state": "unplaced", "reason": reason or PENDING})

    try:
        with db.transaction():
            task, session = _lock_owner(db, device, req, task_id)
            _task_id, state, task_state, _depth, _moved, _held = session
            if over(req.kind, state=state, task_state=task_state):
                return close_ended(db, key, now, operation=req.operation_id, items=req.vault)
            try:
                return _dispatch_run(db, device, req, now, online, task=task, key=key, judge=False)
            except Held as met:  # the ticket's row, tried before any write, or that of the ticket that carries it
                return unlocked(met, owned=True)
    except _Judge:
        return None
    except Ended:
        raise
    except Held as met:  # the task's or the session's row
        return unlocked(met, owned=False)


def _answered(
    db: room.Connection,
    device: UUID,
    req: Request,
    now: datetime,
    online: int,
    *,
    task_id: UUID,
    vm_class: str | None,
    placed: bool,
) -> dict[str, Any] | None:
    """The answer of a poll that needs no judgement, by the path of its start; None when it is to be judged."""
    if placed:
        return work.unjudged(db, device, req, now, task_id=task_id)
    if req.kind == "run":
        return _unjudged_run(db, device, req, now, online, task_id=task_id)
    return _unjudged(db, device, req, now, task_id=task_id, vm_class=vm_class)


def dispatch(
    db: room.Connection,
    device: UUID,
    req: Request,
    now: datetime,
    online: int,
    *,
    effects: Effects,
    switches: Switches | None = None,
    leave: bool = True,
) -> dict[str, Any]:
    """The answer to a request (module docstring). `leave`: a request, whose judgement is always left to the worker
    (`later.left`); False for the worker itself, which judges and gets `Held` when it has to try again."""
    from agent_hub.capacity import later  # noqa: PLC0415 - later calls this module for its judgement

    # the fields only a run may name
    of_run = req.declared is not None or req.model is not None or req.vault is not None
    if (req.kind == "run") != (req.operation_id is not None) or (req.kind != "run" and of_run):
        raise HubError("request_invalid")
    task_id, vm_class = _owner(db, device, req)
    key = (req.session_id, req.ticket, device, req.kind)
    # ML-18 (module docstring, "Room elsewhere"): behind `work_vm_anywhere` a work start of a caller with `work.placed`
    # and `KEPT_DISK_VERSION` or newer is placed on any eligible device (`agent_hub.workplace.store`); one statement,
    # only while it is on.
    # The switch gates only new placements: a ticket placed while it was on is settled on the path of today's answers
    # once it is off (`_unjudged`, `_foreign`, `_close`), and its placement's reports and cancel are served as before.
    # A start without a scope is one of a runner that names none (`_exempt`): never placed, settled the same way; one
    # of an eligible caller whose own device is unready waits for a poll that names it (`_awaits_scope`)
    placed = req.kind == "work" and req.scope is not None and work.anywhere(db, switches, device)
    if leave and not placed:
        req = later.refusing(db, device, req)  # a poll never renews a grant whose refusal is still open
    if req.action == "close":
        # only ends the caller's own ticket (and a run's live attempt, or a work VM's placement that has not started):
        # no placement lock (module docstring)
        return close_or_leave(db, req, key, now, leave=leave)
    if req.unready is not None and not placed:  # the caller's own device can start no work VM now
        return _unready(db, device, req, key, now, task_id=task_id, switches=switches, leave=leave)
    if req.kind == "run" and (switches is None or not switches.enabled(PLACED_TEST_RUNS)):
        # the switch `placed_test_runs` is off: no kind `run`, as before ADR-1776; a close above still ends a ticket
        # from before the switch went off
        raise HubError("request_invalid")
    cap = work_cap.start_cap(switches, req.kind)
    if cap is not None and req.cpus > cap and not _exempt(db, device, req, task_id):
        # ADR-2054 (module docstring, "The one-core rule"): judged before any row of the task or session is taken; the
        # caller's own open ticket of the size, one from before the switch, ends as a close
        closed = close_or_leave(db, req, key, now, leave=leave)
        return closed if later.POLL_AFTER in closed else work_cap.start_refused(req.cpus, cap)
    try:
        unjudged = _answered(db, device, req, now, online, task_id=task_id, vm_class=vm_class, placed=placed)
    except Ended:
        if not leave:
            raise
        unjudged = later.waits(req)  # the worker ends, renews or settles the ticket, as after `close_or_leave`
    if unjudged is not None:
        if req.kind == "run" and unjudged.get("placement_state") == "lost":
            # a started test whose target fell silent: its task no longer works (ADR-4759), after the commit
            effects.signal(runplace.SIGNAL, task_id=task_id)
        return later.told(db, device, req, unjudged, now) if leave else unjudged
    if leave:
        # a judgement reads every device of the workgroup: never in a request, also while its locks are free (ADR-1191,
        # V23 of the hub call inventory)
        return later.left(db, device, req, now, task_id=task_id, vm_class=vm_class, placed=placed)
    return judge_start(
        db, device, req, now, online, effects=effects, task_id=task_id, vm_class=vm_class, placed=placed, key=key
    )


def judge_start(
    db: room.Connection,
    device: UUID,
    req: Request,
    now: datetime,
    online: int,
    *,
    effects: Effects,
    task_id: UUID,
    vm_class: str | None,
    placed: bool,
    key: tuple[Any, ...],
) -> dict[str, Any]:
    """The judgement of `dispatch`, made by the worker of `agent_hub.capacity.later` alone: in a savepoint, so one that
    meets a held row gives the placement lock and its `lock_timeout` back; `Held` when it meets a held lock or row."""
    try:
        with db.transaction():
            if not occupancy.try_alone(db):
                raise Held
            with without_audit_lock(db):
                return _under_lock(
                    db,
                    device,
                    req,
                    now,
                    online,
                    effects=effects,
                    task_id=task_id,
                    vm_class=vm_class,
                    placed=placed,
                    key=key,
                )
    except psycopg.errors.LockNotAvailable as met:
        raise Held from met


def _under_lock(
    db: room.Connection,
    device: UUID,
    req: Request,
    now: datetime,
    online: int,
    *,
    effects: Effects,
    task_id: UUID,
    vm_class: str | None,
    placed: bool,
    key: tuple[Any, ...],
) -> dict[str, Any]:
    """The judgement of `dispatch` under the placement lock; `Held` when a row of the start is held."""
    task, session = _lock_owner(db, device, req, task_id)
    _task_id, state, task_state, _depth, _moved, _held = session
    if over(req.kind, state=state, task_state=task_state):
        return _close(db, key, now, operation=req.operation_id, items=req.vault)
    if placed:
        # the session's device is one candidate among the others: no `stay()`, no move of the task, a subagent's start
        # included (`pinned` holds only the kind `ci` on this path, until ML-20)
        return work.dispatch(db, device, req, now, online, task=task, key=key, effects=effects)
    if req.kind == "run":
        answer = _dispatch_run(db, device, req, now, online, task=task, key=key)
        placed_now = answer.get("placement_state") == "placed" and not answer.get("duplicate")
        if answer.get("state") == "placed" and placed_now:
            # the target learns of its attempt at once, not with its next periodic reconcile: the hint goes out after
            # the commit (`Effects.flush` of the route), as the report and the cancel hint the other device
            effects.hint(answer["device_id"], "reconcile", {})
            # the test now waits for the VM of this attempt, which a runner of before ADR-4759 never says
            effects.signal(runplace.SIGNAL, task_id=task_id)
        return answer
    if vm_class is None or vm_class not in CLASSES or req.cpus not in CLASSES[vm_class].cpus:
        ended = _unoffered_placed(db, device, req, now, key)
        if ended is not None:
            return ended
        raise HubError("request_invalid")
    need = memory_mib(req.cpus, vm_class)
    disk_need = disk.need_mib(req.cpus, vm_class)
    return _dispatch_legacy(
        db,
        device,
        req,
        now,
        online,
        effects=effects,
        task=task,
        key=key,
        session=session,
        need=need,
        disk_need=disk_need,
    )


def _dispatch_legacy(  # the built admission of kinds `work` and `ci`, unchanged
    db: room.Connection,
    device: UUID,
    req: Request,
    now: datetime,
    online: int,
    *,
    effects: Effects,
    task: TaskRow,
    key: tuple[Any, ...],
    session: Any,
    need: int,
    disk_need: int,
) -> dict[str, Any]:
    """The admission of a work or CI start (kinds `work` and `ci`), as built before ADR-1776; never a `test.run`."""
    assert req.kind != "run"
    _task_id, _state, _task_state, depth, moved, held = session
    row = ticket(db, TICKET_SQL, key)
    if row is None:
        if req.action != "poll":
            return {"state": "closed"}
        seq, row = first(db, req, key, TICKET_SQL, need=need, disk_need=disk_need, now=now)
        retry, created = now, now  # a new ticket has no grant, so no order to renew
    refused = req.action == "refuse"
    if row is not None:
        seq, cpus, memory, kind, target, granted, closed, expires, retry, created, yielding, live_placement = row
        if (cpus, kind) != (req.cpus, req.kind) or (memory != need and req.kind != "work"):
            raise HubError("request_invalid")
        if closed is not None:
            return work.closed_poll(db, seq, now) if req.kind == "work" else {"state": "closed"}
        refused = req.refuses(granted)  # a kept refusal of an earlier grant is a poll of this one
        foreign = _foreign(req, device, target=target, memory=memory, need=need, live_placement=live_placement)
        if live_placement:
            # placed while `work_vm_anywhere` was on (module docstring, "Room elsewhere"): its unstarted placement is
            # withdrawn - its target deletes the VM - and the ticket is judged anew below in the caller's class
            work.withdraw(db, seq, now)
        if target is not None and not refused and not held and expires > now and not foreign:
            # a live grant: the poll renews its lease, so a long physical check does not lose it; it answers the
            # grant's own kind, so a lost `grant_yield` is not repeated as a grant without the order
            db.execute("UPDATE hub.work_start SET expires_at=%s WHERE seq=%s", (now + LEASE, seq))
            return {"state": GRANT_YIELD if yielding else "grant"}
        # A lapsed lease that nobody closed (a slow check, a hub that did not answer) is taken up again: its grant is
        # void (another start may hold the device now), and the ticket keeps its place in the order.
    # a ticket of before migration 20261218034512_work_start_reason learns its disk at its next poll
    # judged again: a grant it held is void, and so is its time (`disk.reservations` never counts it against itself);
    # its RAM is the caller's class's again (a placed ticket's was its target's)
    db.execute(
        "UPDATE hub.work_start SET target=NULL,granted_at=NULL,expires_at=%s,disk_mib=%s,memory_mib=%s WHERE seq=%s",
        (now + LEASE, disk_need, need, seq),
    )
    if held:
        return _held_move(db, device, req, seq=seq, created=created, disk_need=disk_need, now=now)
    if retry > now and not refused:
        return {"state": "waiting"}
    # While an older ticket of the same device is due (its retry time passed within the last interval and its runner
    # has not polled since), this ticket leaves the device's next local grant to it: the device's own starts keep their
    # order. It is judged in full all the same, so a move to another device is never held back, and it is judged again
    # after one retry interval like every ticket: no number of older tickets can starve it. Tickets that wait on
    # another device never count here, nor do tickets whose disk did not fit the device at their last judgement: they
    # would not take the grant, so a start too large for the device never holds back a smaller one (head of line).
    ahead = db.execute(AHEAD, (seq, device, now, now - RETRY, now, DISK)).fetchone()
    source = room.device(db, device, now)
    reads = disk.Reads(db, now)
    result, reason, elsewhere = _admit(  # a reason with every verdict but a grant
        db,
        task,
        source,
        req,
        now,
        need=need,
        disk_need=disk_need,
        online=online,
        effects=effects,
        pinned=req.kind == "ci" or depth != 0,
        cooling=rebalance.cooling(moved, now),
        refused=refused,
        turn=ahead is not None,
        spare=_spare(db, device, req, task.id, now=now, online=online, since=created),
        reads=reads,
    )
    found = None
    if reason is not None:
        # ML-16 (`agent_hub.capacity.held`): why it waits, with the figures the judgement read - the caller's disk
        # reservations were read by `_admit` on every path without a grant, so this reads nothing again (ADR-1191)
        caller = str(source.device_id)
        reserved = reads.of([caller]).get(caller, disk.NONE)
        found = held_back(
            reason,
            source.capacity,
            cpus=req.cpus,
            memory_mib=need,
            disk_mib=disk_need,
            reserved=reserved,
            elsewhere=elsewhere is True,
        )
    answer = _judged(
        db,
        device,
        req,
        source=source,
        seq=seq,
        now=now,
        created=created,
        disk_need=disk_need,
        verdict=(result, reason),
        elsewhere=elsewhere,
        held=None if found is None else kept(found, now),
    )
    if answer.get("state") == "waiting" and found is not None:
        answer["held_back"] = found
    return answer


def _judged(
    db: room.Connection,
    device: UUID,
    req: Request,
    *,
    source: room.Device,
    seq: int,
    now: datetime,
    created: datetime,
    disk_need: int,
    verdict: Verdict,
    elsewhere: bool | None,
    held: Jsonb | None,
) -> dict[str, Any]:
    """Record a judgement that placed nothing elsewhere: `impossible` ends the ticket, a wait past the backstop too;
    else the grant on the caller (or none) with the retry time and the reason; each records room elsewhere
    (`elsewhere`, module docstring) and, without a grant, its figures (`held`, `HELD_SQL`)."""
    result, reason = verdict
    if result == IMPOSSIBLE:
        answer = impossible(source_max(db, device), disk_need, req.cpus)
        return _end(db, seq, reason, answer, now, elsewhere=elsewhere, held=held)
    granted = result in ("grant", GRANT_YIELD)
    rollout, counted_from = ({}, created) if granted else _rollout(db, seq, created, now)
    if not granted and reason in BOUNDED and now - counted_from >= BACKSTOP:
        answer = waited(
            source_max(db, device),
            disk_need,
            req.cpus,
            now - counted_from,
            reason,
            source=source.capacity,
            bound="the controller of its CI check" if req.kind == "ci" else "the device of its session",
            elsewhere=elsewhere,
        )
        return _end(db, seq, reason, answer, now, elsewhere=elsewhere, held=held)
    # a grant reserves the disk its clone takes, the larger of its class disk and the work image's clone base, as it was
    # admitted (`disk.clone_mib`): `diskroom.reservations` counts it - also once the ticket closed - until the next
    # measurement holds it (release review of #1895); a ticket without a grant keeps its class disk
    reserve = disk.clone_mib(source.capacity, disk_need) if granted else disk_need
    db.execute(
        "UPDATE hub.work_start SET target=%s,granted_at=%s,retry_at=%s,reason=%s,yield_pool=%s,disk_mib=%s,"
        f"{COUNTED_SQL},{ELSEWHERE_SQL},{HELD_SQL} WHERE seq=%s",
        (
            device if granted else None,
            now if granted else None,
            now + RETRY,
            reason,
            result == GRANT_YIELD,
            reserve,
            counted(reason, counted_from, now),
            elsewhere,
            elsewhere,
            held,
            seq,
        ),
    )
    return {"state": result, **rollout}


ROLLOUT_SQL = (
    "SELECT d.placement_paused_release IS NOT NULL AND d.placement_paused_at > %s, w.rollout_at, w.reason"
    " FROM hub.work_start w JOIN hub.device d ON d.id = w.caller WHERE w.seq = %s"
)
"""Whether a release request holds the ticket's device closed (`agent_hub.release.rollout`), not longer than
`ROLLOUT_MAX`, from when the backstop counts the ticket's wait (`COUNTED_SQL`), and the reason of its last judgement:
two reads by primary key."""
COUNTED_SQL = "rollout_at=%s"
"""The part of a judgement's update that keeps the time the backstop counts from (`counted`): it costs no statement of
its own."""


def counted(reason: str | None, counted_from: datetime, now: datetime) -> datetime:
    """The parameter of `COUNTED_SQL`: a judgement with a reason the backstop bounds (`BOUNDED`) keeps the time that
    wait began (`counted_from` of `_rollout`); one with a grant (`reason` None) or another reason marks the ticket
    with its own time."""
    return counted_from if reason in BOUNDED else now


def _rollout(db: room.Connection, seq: int, since: datetime, now: datetime) -> tuple[dict[str, Any], datetime]:
    """The added field `rollout` of a waiting answer and the time the backstop counts from (module docstring, "During a
    rollout") for a ticket without a grant that waits since `since`. While a rollout holds the caller's device closed
    the ticket is marked with this answer and counts from now; afterwards it counts from its last mark, so a start
    that waited through a rollout has the whole backstop once the devices are open. A ticket whose last judgement gave
    a grant or a placement (no reason) or named a reason the backstop does not bound (`BOUNDED`) counts from now: only
    this judgement can find the disk short, however long ago the last one was. The caller holds the ticket's row."""
    row = db.execute(ROLLOUT_SQL, (now - ROLLOUT_MAX, seq)).fetchone()
    assert row is not None  # the caller holds the ticket's row, and a device row stays
    closed, last, reason = row
    if closed:
        db.execute("UPDATE hub.work_start SET rollout_at=%s WHERE seq=%s", (now, seq))
        return {"rollout": True}, now
    if reason not in BOUNDED:
        return {}, now
    return {}, since if last is None else max(since, last)


ELSEWHERE_SQL = "room_elsewhere=COALESCE(room_elsewhere OR %s::boolean, room_elsewhere, %s::boolean)"
"""The record of room elsewhere (module docstring), its judgement given twice: true once true, false only while it
was never true, unchanged by a grant (None)."""
HELD_SQL = "held=%s::jsonb"
"""The figures of a judgement without a grant (`agent_hub.capacity.held.kept`), written with its reason and without a
statement more; None (a grant, an end that judged nothing) clears them, as every other statement that writes a reason
does, so no figures of an earlier judgement stand beside the same reason when it comes again."""
KEPT_SQL = "held=CASE WHEN reason=%s THEN held END"
"""In the place of `HELD_SQL` where a statement writes the reason of its parameter without a judgement of its own and
that may be the one the ticket has already (`_held_move`, `_end` with `told`): the figures of that reason stay, with
their own time, and those of another one go."""


_UNTOLD: ContextVar[bool] = ContextVar("work_start_untold", default=False)
"""Whether the judgement running here is one whose answer no request waits for (`untold`)."""
UNTOLD_SQL = (
    f"UPDATE hub.work_start SET retry_at=%s,reason=COALESCE(%s,reason),{ELSEWHERE_SQL},{HELD_SQL},"
    "rollout_at=CASE WHEN reason=ANY(%s) THEN rollout_at ELSE %s END WHERE seq=%s"
)
"""What the final answer `impossible` of the worker writes on its ticket, which stays open until a request tells it:
due at once, its reason, its record of room elsewhere, its figures (`HELD_SQL`), and the time the backstop counts from.
That stays only when the judgement before named a bounded reason too (`BOUNDED`; `reason` in the `CASE` is still that
one), else the wait began with this judgement, as `_rollout` counts it: a hub that lost the answer never ends the start
for a wait that was none."""
UNTOLD_KEPT_SQL = UNTOLD_SQL.replace(HELD_SQL, KEPT_SQL)
"""The same where the end judged nothing (`_end`, `told`)."""


@contextmanager
def untold() -> Iterator[None]:
    """The judgement of the hub's worker (`agent_hub.capacity.later.judge`): its final answer `impossible` leaves the
    ticket open (`_end`), since a closed one would answer its next poll `closed` without the hub's words. Everything
    else the judgement writes stands as with an answer told at once."""
    token = _UNTOLD.set(True)
    try:
        yield
    finally:
        _UNTOLD.reset(token)


def _end(
    db: room.Connection,
    seq: int,
    reason: str | None,
    answer: dict[str, Any],
    now: datetime,
    *,
    elsewhere: bool | None = None,
    held: Jsonb | None = None,
    told: bool = False,
) -> dict[str, Any]:
    """A final answer: the ticket is closed, so no poll waits for it and the monitoring no longer counts it; a judgement
    that ended it records room elsewhere (`elsewhere`, module docstring) and its figures (`held`, `HELD_SQL`).
    `told`: the end judges nothing, so the figures stay only while `reason` is the one they belong to (`KEPT_SQL`: an
    answer the ticket holds already, `agent_hub.capacity.later`; a held move). The worker's `impossible` leaves the
    ticket open for the request that tells it (`untold`)."""
    if answer["state"] == IMPOSSIBLE and _UNTOLD.get():
        kept = reason if told else held
        statement = UNTOLD_KEPT_SQL if told else UNTOLD_SQL
        db.execute(statement, (now, reason, elsewhere, elsewhere, kept, sorted(BOUNDED), now, seq))
        return answer
    db.execute(
        f"UPDATE hub.work_start SET closed_at=%s,reason=%s,{ELSEWHERE_SQL},{KEPT_SQL if told else HELD_SQL}"
        " WHERE seq=%s",
        (now, reason, elsewhere, elsewhere, reason if told else held, seq),
    )
    return answer


def source_max(db: room.Connection, device: UUID) -> int | None:
    """The most disk one work VM can ever get on the device (`disk.MAX` of its capacity), None while it reports none."""
    row = db.execute("SELECT (capacity->>%s)::bigint FROM hub.device WHERE id=%s", (disk.MAX, device)).fetchone()
    return None if row is None or row[0] is None else int(row[0])


def source_capacity(db: room.Connection, device: UUID) -> Capacity:
    """The capacity the device reported last, for a refusal without a judgement of its own (`later`): the figures the
    judgement before it read are not kept."""
    row = db.execute("SELECT capacity FROM hub.device WHERE id=%s", (device,)).fetchone()
    return Capacity.of(None if row is None else row[0])


def _gib(mib: int) -> str:
    """A disk figure for a refusal: exact in GiB, else in MiB, so a figure is never named smaller than it is."""
    return f"{mib} MiB" if mib % 1024 else f"{mib // 1024} GiB"


def impossible(max_mib: int | None, need: int, cpus: int) -> dict[str, Any]:
    """The answer `impossible` with the reason `disk` (module docstring): the disk the size needs and the most the
    session's device gives one VM, and a message that says what the requester can do; it says VM, since the start may be
    that of a work VM or of a test VM."""
    most = "" if max_mib is None else f"; its device gives one VM at most {_gib(max_mib)}"
    return {
        "state": IMPOSSIBLE,
        "reason": DISK,
        "need_mib": need,
        "max_mib": max_mib,
        "message": f"A VM of {cpus} cores needs {_gib(need)} of disk, which no device this session may use"
        f" can ever hold{most}. Ask for fewer cores.",
    }


def waited(
    max_mib: int | None,
    need: int,
    cpus: int,
    age: timedelta,
    reason: str | None,
    *,
    source: Capacity | None = None,
    bound: str | None = None,
    elsewhere: bool | None = None,
) -> dict[str, Any]:
    """The answer `impossible` with the reason `wait` (module docstring, `BACKSTOP`): the ticket waited for the disk
    or for the move of its task longer than the backstop allows; the message names what it waited for and what the
    requester can do. For the disk it names what the start is weighed with on the session's device of the capacity
    `source` (`disk.weighed_mib`, as `held.held_back` while it waited; None for a start judged over several devices:
    `disk.start_mib`); `need_mib` stays the disk of the size. It advises fewer cores only above one core and where they
    help: for another wait, and where the device weighs the whole disk of the size and that is more than its clone base,
    which every size needs; the charge of a start is nearly the same for every size. `bound`: the one device a start
    that waited for the disk could start on, in words; the message then names that binding instead of every device the
    session may use, the most that device gives one VM where that is less than the VM needs (`disk.never`), and with
    `elsewhere` (the ticket's last judgement, module docstring "Room elsewhere") that another device had room."""
    weighed, base = disk.start_mib(need), 0
    if source is not None:
        weighed, base = disk.weighed_mib(source, need), source.optional.get(disk.BASE, 0)
    smaller = need > base and disk.start_mib(need) < need == weighed  # a smaller size is weighed with less
    fewer = "ask for fewer cores, " if cpus > 1 and (smaller or reason in (MOVING, INELIGIBLE)) else ""
    advice = f"{fewer}end work VMs you no longer need, or ask again later."
    advice = advice[0].upper() + advice[1:]
    what = (
        "the move of its task to a device with room"
        if reason == MOVING
        else "a device that may take a placed test run (an updated platform device or own device of the organization)"
        if reason == INELIGIBLE
        else f"{_gib(weighed)} of disk"
    )
    outcome = " and no device this session may use came free."
    if bound is not None and reason == DISK:
        why = "had no room for it"
        if source is not None and disk.never(source, need):
            why = f"gives one VM at most {_gib(source.optional[disk.MAX])}"
        outcome = f" on {bound}, the only device it may start on, and that device {why}."
        if elsewhere:
            outcome += ELSEWHERE
    return {
        "state": IMPOSSIBLE,
        "reason": WAIT,
        "need_mib": need,
        "max_mib": max_mib,
        "message": f"A VM of {cpus} cores waited {int(age.total_seconds())} s for {what}{outcome} {advice}",
    }


def attempts(need: int, cpus: int, failed: int) -> dict[str, Any]:
    """The answer `impossible` with the reason `wait` for a `test.run` whose start ended before its start on
    `runplace.RUN_ATTEMPTS` devices (refused, lost or not transferred in time): the hub tries it no more."""
    return {
        "state": IMPOSSIBLE,
        "reason": WAIT,
        "need_mib": need,
        "max_mib": None,
        "message": f"The test run of {cpus} cores could not be started on {failed} devices one after another (refused,"
        " silent or its workspace did not arrive in time). Ask again later.",
    }


def waiting(db: room.Connection, devices: list[str], now: datetime) -> dict[str, dict[str, Any]]:
    """The central work starts that wait now, per caller device of `devices` (the device monitoring): the tickets
    without a grant whose lease is live - a closed, granted or lapsed ticket (its runner no longer polls) is not
    counted, and each ticket counts once, for its caller -, the time the oldest of them was asked first, and how many
    wait for each reason (`REASONS`; `new` for a ticket not judged yet). A device without such a ticket is absent. A
    placed run (`NOT_PLACED_RUN`) or a placed work VM (`workplace.store.LIVE_WORK_PLACEMENT`, ML-18), which holds no
    grant from `accepted` on, does not wait."""
    if not devices:
        return {}
    rows = db.execute(
        "SELECT w.caller::text, w.reason, count(*), min(w.created_at) FROM hub.work_start w"
        " WHERE w.caller = ANY(%s::uuid[]) AND w.closed_at IS NULL AND w.target IS NULL AND w.expires_at > %s"
        f" AND {NOT_PLACED_RUN} AND {work.LIVE_WORK_PLACEMENT} GROUP BY w.caller, w.reason",
        (devices, now),
    ).fetchall()
    found: dict[str, dict[str, Any]] = {}
    for caller, reason, count, since in rows:
        entry = found.setdefault(caller, {"waiting": 0, "since": since, "reasons": {}})
        entry["waiting"] += int(count)
        entry["since"] = min(entry["since"], since)
        entry["reasons"][reason or "new"] = int(count)
    return {
        caller: {
            "waiting": entry["waiting"],
            "oldest_since": format_time(entry["since"]),
            "oldest_seconds": max(int((now - entry["since"]).total_seconds()), 0),
            "reasons": dict(sorted(entry["reasons"].items())),
        }
        for caller, entry in found.items()
    }
