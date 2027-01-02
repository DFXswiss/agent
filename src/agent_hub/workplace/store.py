"""Work VMs the hub places on any eligible device with room (ML-18 of docs/platform/runner-host-inventory.md, second
part; ADR-1774 V1, V3 and V4, ADR-2020 D-2020-13 and D-2020-14; the owner's E-78 sharpening of 2026-12-22: "alle VM
muessen austauschbar sein, es muss vollstaendig egal sein auf welchem geraet die vm laeuft").

Behind the switch `work_vm_anywhere` (`agent_hub.features.WORK_VM_ANYWHERE`, its environments in
`src/agent_hub/features.json`) a work start of kind `work` - the work VM and the browser VM of a session, a subagent's
as well - is no longer bound to the session's device. The hub judges every eligible device of the task's workgroup with
the same checks, the session's own device as one candidate among the others (`admit`), and places the start on the
first device by the occupancy order of ADR-1452 that has room: one row of `hub.work_placement` (migration
`20261222222426_work_placement`), and the ticket's grant names that device, which books its RAM and disk there like
every grant. No session or task moves to place one of its VMs (ADR-1774 section 3): `rebalance.consider` is not called
on this path. The module stands on its own: it reads and writes only `hub.work_start`, `hub.work_placement` and what
every admission reads.

**Who takes part.** A start goes this way only while the switch is on and its caller announced `work.placed`
(`agent_hub.device.features.WORK_PLACED`); a target must have announced it as well, take part in the organization's
placements (`PARTICIPANT_SQL`: an active certified platform device or an own device of the task's organization, whose
keys the source reads from its own verified logs) and have a known class. Every other runner keeps today's answers
(`agent_hub.capacity.starts`), and the hub places no start on a target without the feature.

**A session on an own device stays with its organization** (rule E-62, ADR-101): a start whose caller is an own device
goes only to own devices of that organization, each judged alike (`eligible`). A command of its session may name vault
items or SSH keys, which such a device opens, and that is known only after the VM was placed; a platform device never
gets a credential in a form it can use. The runner that opens the item checks the target itself
(`agent_runner.workvm.manager.WorkVms.credentials_allowed`) and does not rely on this choice. A start of a session on a
platform device, which gets no item for a VM, may take every device as before.

**The life of a placement** (each step one guarded `UPDATE`; a repetition or a race changes nothing twice):

- `placed`: the target lists it in `work_placements` of its desired state (`orders`) and gets the hint `reconcile`.
- `accepted`: its physical check obtained the VM (sized by its own class table); the ticket's grant goes back in the
  same statement, so the boot never holds the target's other starts. A refusal (`refused`) or a lease that ran out
  before the start (`lost`) ends only this placement: the next poll of the source places the start again with that
  device left out for `REFUSAL_HOLD`. The source's own device is left out the same way while its request says that it
  can start no work VM now (`starts.Request.unready`, `admit`).
- `running`: the VM booted (`started`); the ticket closes, and the source's poll of the closed ticket answers the
  placement (`closed_answer`), so the source records the target with the VM. The target reports `alive` within
  `ATTEMPT_LEASE`. A lease that runs out while running ends the placement `lost`: the source's VM is lost, as a VM whose
  host went silent on its own device.
- `stopped`: the source stopped the VM (`stop`); see "A stopped VM keeps its disk".
- `ended`: the target deleted the VM (`ended`); or `cancelled` by the source (`cancel`: the VM's release or stop, the
  end of its session), or by the hub on the target's next report once the source is gone (`source_gone`: its session
  ended or its task closed; before the start also its ticket's time lapsed), or because the source no longer knows it
  (`held`), or `withdrawn` before its start when its ticket comes back on the path of today's answers (the switch went
  off, or the source no longer takes part; `withdraw`, called by `agent_hub.capacity.starts.dispatch`) or when its
  target's runner fell below the version (`settle`, "The runner version").

**A stopped VM keeps its disk**, by the rules of a stopped VM on its session's own device (13-work-vm.md section 7):

- `stop` turns `running` into `stopped` with `kept_until`, the stop plus the target's own
  `decisions.idle.workvm_keep_stopped_s` (24 hours unless decided otherwise). The target's orders list the placement as
  `stopped`: it ends the VM and keeps the disk, sealed with the task's key as before. A stopped placement has no lease,
  so a target that goes offline loses nothing; it takes disk on its target, no RAM and no CPU
  (`agent_hub.scheduler.diskroom`, `agent_hub.scheduler.occupancy`).
- `resume` turns it back into `placed` on the same target, never on another one, and leaves `kept_until` set until the
  VM runs: a `placed` or `accepted` placement with `kept_until` is a resume, and its target starts the kept disk, never
  a new one. As for a local resume no admission runs before it: the target's physical check decides about the room. A
  target the hub does not see online, whose runner is below `KEPT_DISK_VERSION` or that no longer announces
  `work.placed` is answered at once (`TARGET_OFFLINE`, `TARGET_OUTDATED`), nothing changes.
- A resume ends: a refusal, a lease that ran out before the VM ran, or `RESUME_WITHIN` since its begin without a VM
  (`settle`) puts the placement back to `stopped` with the reason and the original `kept_until`. The time holds also
  while the target reports, so a target that hangs, or that comes back when nobody waits any more, boots no VM. Every
  request and report settles the resume first, and the job `workplace.kept` settles one nobody asks about.
- `resumed_at` names the attempt: None for the first start, then the time of the newest resume, never the same twice.
  The orders and the answers of `stop` and `resume` name it, and the target's reports and the source's requests say
  which one they mean. One that means an older attempt changes nothing, however late it arrives: a report answers
  `stopped`, since that attempt's VM must not run, and a request answers the placement as it is. A source that does not
  know whether its resume arrived asks again with the same value and learns the new one; only then it stops it.
  A stop of a placement that is stopped already gives up a resume the hub may not have got yet, so it names the attempt
  anew as well, without a resume (`GIVEN_UP_SQL`): that resume starts nothing when it arrives later, also when the
  target was offline in between or the source forgot at its restart that it had asked.
- A target whose runner restarted serves no call of before, since only the former runner knew which calls ran. When it
  had stopped the VM itself by then (idle), it reports `stopped`: `running` becomes `stopped` as by `stop`, `kept_until`
  counts from the report, and the source, which learns it from its next poll, resumes the disk under a new call key.
- A target deletes a disk only after the hub ended its placement or once the last `kept_until` the hub named passed. So
  a VM it can serve no more - its runner restarted while the VM ran, or it was idle for its whole keep time - it reports
  `ending` first: under the same locks as a stop and a resume the hub ends a placement that runs, and answers one that
  was stopped or resumed meanwhile as it is, whose disk stays. A start that goes on keeps its state.
- Every answer `stopped` to a report names the `kept_until` that holds (`_told`), without a statement of its own. It is
  left out while the newer attempt runs, because no time counts then.
- A target that no longer has the disk reports `ended`, which ends the placement.
- A resume never moves to another device, although a start may take any (rule E-92): the disk is on this one.
- The job `workplace.kept` (`agent_hub.workplace.jobs`) ends a stopped placement once `kept_until` passed, its session
  ended or its task closed; `workplace.switched_off` ends it while the switch is off. A stop or a resume that comes
  before the job ends it as well (`_own`). The target deletes the disk as it deletes every VM its orders no longer
  list, so one that was offline does it when it comes back.

**A placement never outlives its source's record.** The target's reports renew a running placement for as long as its VM
runs, whether or not the source still knows it: a source that crashed before it recorded the VM, or lost its record,
would leave the VM running until its session ends. So the source reports every minute the complete list of the
placements it holds (`held`). A running or stopped one, or one it resumes, that two reports in a row do not name ends
`cancelled` with the reason `SOURCE_FORGOT`. Only reports end it: one missing report, a source that is offline and a
source that sends no such list (an older runner, or one that does not announce `work.placed`) end nothing.

The switch gates only new placements (`admit` runs only while it is on): `report`, `cancel`, `stop`, `held` and `orders`
serve every placement that exists, so one made while it was on is settled after it went off. While it is off the job
`workplace.switched_off` (`agent_hub.workplace.jobs`) ends every running or stopped placement, whose VM no session can
call then, and an unstarted one whose source fell silent: `cancelled` with the reason `switched_off`; a resume ends it
the same way at once.

**The runner version.** The runner of the caller and of the target must be at least
`agent_hub.device.runner_version.KEPT_DISK_VERSION`; an older one, which names no scope of its start and does not hold
a waiting start to the cap again before it takes a placement, as a target holds no ordinary placed VM to the cap and
samples a placed test VM as a work VM, may refuse a placed VM above one core while the one-core rule is on (also the
test VM of a `test.run`, placed with its cores) or may delete a disk the hub still keeps; such a runner and one of an
unknown version count as without `work.placed` for every new start and for a resume on their device, so the switch
waits for no device's update. A target that falls below it, or whose version is no longer known, keeps what
runs or is stopped there: its orders still list it, since a disk they do not list is deleted, and its reports count as
before. What has not started yet does not start on it (`Placement.withheld`), also after it was delivered or accepted:

- its orders leave out a first start and list a resume as `stopped` with its `kept_until`, so the disk stays (`orders`);
- the source's next request (`settle`) or the target's next report (`report`), whichever comes first, ends the first
  start `cancelled` with `WITHDRAWN` and gives the ticket back, so another device is judged, and puts the resume back to
  `stopped` with `TARGET_OUTDATED` and its first `kept_until`. The report, a late `started` as well, is answered with
  that state, as every report of a placement that ended or was stopped: the target deletes that VM, or stops it and
  keeps the disk. No call reached it, since the source opens the calls only once the hub says `running`.

A target that is of the version again before either came goes on with the start.

**What the VM is for.** The source names with its work start the scope its own executors set (`starts.Request.scope`,
while the device state carries `work_start_scope`): `run` for the test VM of one `test.run`, `task`, `session` or
`browser` for an ordinary work VM; a start that names none is never placed (`starts.dispatch`). The placement keeps the
word of the request that made it (`hub.work_placement.scope`, migration `20261229121500_work_placement_scope`; NULL for
a placement made before), and the target's orders name it (`orders`). The target holds an ordinary placed VM to the
one-core cap and to the bound of its work VMs, a placed test VM to the bound of its test VMs, also at a resume, and
samples it with the purpose the scope gives (`agent_runner.workvm.placed_target`). The hub lifts the cap only for a
start named `run` while its session's `test.run` runs (`starts._exempt`).

Only metadata is written: IDs, devices, the size, states, reasons and times. The session's calls, their input and output
and the workspace pass between the two devices as sealed records (`agent_runner.workvm.remote`) and are kept nowhere
(rule E-67); the stream that carries them between the devices is not part of this module.

ADR-1191: every function issues a fixed, small number of statements over primary keys or the partial indexes of the
live placements (`work_placement_live`, `work_placement_target`); `admit` reads the workgroup's candidates once and the
bookings of the ranked devices in three statements plus the batched needs of the tasks a move books there, at most four
more (`booked`, which is `agent_hub.capacity.room.booked_many` with `need_many`), and for a test VM what is kept for the
measuring runs (`agent_hub.measuring.share.kept`: one statement while none of their VMs waits).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.capacity import disk, room
from agent_hub.capacity.held import held_back
from agent_hub.capacity.held import kept as kept_figures
from agent_hub.capacity.room import booked_many as booked
from agent_hub.crypto import ids
from agent_hub.crypto.encoding import format_time
from agent_hub.db import kept
from agent_hub.db.kept import Read
from agent_hub.device import decisions, runner_version
from agent_hub.device.features import WORK_PLACED, features_and_version
from agent_hub.errors import HubError
from agent_hub.features import WORK_VM_ANYWHERE, Switches
from agent_hub.measuring import share
from agent_hub.runplace import store as runplace
from agent_hub.runplace.store import lapsed, served
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Candidate, Capacity, failing_last
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.vm_size import CLASSES, memory_mib

Connection = Any
EVENTS = frozenset({"accepted", "refused", "alive", "started", "stopped", "ending", "ended"})
REASON_CANCEL = frozenset({"released", "stopped", "session_ended", "task_closed", "restart"})
"""Why the source ends its placement (`cancel`): the VM's release or stop, the end of its session or task, or the
source's restart."""
LIVE = ("placed", "accepted", "running")
STARTING = ("placed", "accepted")
"""The states of a first start or a resume whose VM does not run yet."""
STOPPED = "stopped"
"""The state of a placement whose VM the source stopped and whose disk its target keeps until `kept_until`."""
KEEP_FIELD = "idle.workvm_keep_stopped_s"
KEEP_STOPPED_S = 86_400
"""How long a target keeps the disk of a stopped VM: its own decision `KEEP_FIELD`, the default of every device without
one (migration `20261221211500_device_decision`)."""
EXPIRED = "keep_expired"
"""The reason of a stopped placement whose disk was kept for its whole time."""
SWITCHED_OFF = "switched_off"
"""The reason of a placement the hub ended because the switch `work_vm_anywhere` is off."""
TARGET_OFFLINE = "device_offline"
"""The reason in the answer to a resume whose target the hub does not see online; the placement stays `stopped`."""
TARGET_OUTDATED = "device_outdated"
"""The reason in the answer to a resume whose target may get no work VM now: its runner is below
`agent_hub.device.runner_version.KEPT_DISK_VERSION` or no longer announces `work.placed`; the placement stays
`stopped`. Also the reason of a placement that is `stopped` again because its target's runner fell below that version
before the resumed VM ran (`settle`)."""
RESUME_WITHIN = timedelta(minutes=5)
"""How long a resume may take from `resumed_at` until its VM runs: longer than a source waits for it (180 s), so it ends
only a resume nobody waits for. A hub that was away meanwhile ends it as well; the disk stays, and the source resumes
again."""
START_TIMEOUT = "start_timeout"
"""The reason of a placement that is `stopped` again because its resume took longer than `RESUME_WITHIN`."""
SESSION_ENDED = ("stopping", "stopped", "failed")
"""The session states in which its placed work VM ends (`source_gone`): only a session that ends."""
ATTEMPT_LEASE = runplace.ATTEMPT_LEASE
"""How long a target has between two reports of a placement before the hub counts it `lost`: the lease of a placed
run's attempt, three report intervals of 30 s; the hub's time of serving (`served`, `lapsed`) is the placed runs'
one."""
REFUSAL_HOLD = timedelta(seconds=60)
"""How long a device that refused or lost a ticket's placement is left out of that ticket's placement: long enough for
the next device to be asked first, never for good."""
REASON_LOST = "device_lost"
SOURCE_GONE = "source_gone"
"""The reason of a placement ended before its start because its source no longer holds its ticket."""
SOURCE_FORGOT = "source_forgot"
"""The reason of a running placement its source no longer named in two reports in a row (`held`)."""
FORGOTTEN_AFTER = timedelta(seconds=45)
"""How long after the first report without a placement a later one counts as the next in a row: below the source's
interval of 60 s, above every repetition of the same report."""
HELD_STEP = 100
"""The placements one report changes at most; the next report takes the rest."""
INELIGIBLE = "ineligible"
"""The reason of a ticket no device of the workgroup may take as a placed work VM now (`admit`); judged again every
retry (migration `20261219103000_run_placement` admitted it in `hub.work_start.reason` for the placed runs; a placed
work VM uses the same reason)."""
PARTICIPANT_SQL = "d.state = 'active' AND (d.kind = 'platform' OR (d.kind = 'org' AND d.owner_org = %s))"
"""The devices that may take part in the placed work VMs of an organization's task: active certified platform devices
(their keys are in every runner's verified platform log) and active own devices of that organization (their keys are in
its verified membership log, which every device of its workgroups holds) - each judged alike; `eligible` leaves the
platform devices out for a caller that is an own device."""
PLATFORM = "platform"
"""`hub.device.kind` of a platform device; `eligible` takes every other kind of a caller for an own device."""
OWN = "org"
"""`hub.device.kind` of an organization's own device."""


def anywhere(db: Connection, switches: Switches | None, device: UUID) -> bool:
    """Whether a start of kind `work` of `device` is placed on any eligible device (module docstring, "Who takes
    part"): the switch is on, the caller announced `work.placed` and its runner keeps the disks of placed VMs
    (`runner_version.keeps_disks`). No statement while the switch is off, one while it is on."""
    if switches is None or not switches.enabled(WORK_VM_ANYWHERE):
        return False
    features, version = features_and_version(db, device)
    return WORK_PLACED in features and runner_version.keeps_disks(version)


@dataclass(frozen=True)
class Placement:
    id: UUID
    work_start: int
    session_id: UUID
    task_id: UUID
    source: UUID
    target: UUID
    cpus: int
    state: str
    expires_at: datetime
    accepted_at: datetime | None
    kept_until: datetime | None = None
    """Until when the target keeps the disk; set while the VM is stopped and until its resume runs."""
    resumed_at: datetime | None = None
    """When its newest resume began, or the name a repeated stop gave the attempt (`GIVEN_UP_SQL`); None before
    either."""
    outdated: bool = False
    """Whether its target's runner was below `runner_version.KEPT_DISK_VERSION` or unknown when it was read."""

    @property
    def withheld(self) -> bool:
        """Whether its VM may not start on its target any more (module docstring, "The runner version")."""
        return self.outdated and self.state in STARTING

    @property
    def started(self) -> bool:
        """Whether its VM ran once: it runs, is stopped or is being resumed."""
        return self.state == "running" or self.kept_until is not None

    @property
    def attempt(self) -> str | None:
        """`resumed_at` as the orders, answers, reports and requests name it (module docstring)."""
        return None if self.resumed_at is None else format_time(self.resumed_at)


_COLUMNS = (
    "id, work_start, session_id, task_id, source, target, cpus, state, expires_at, accepted_at, kept_until, resumed_at,"
    f" (SELECT NOT {runner_version.keeps_disks_sql('d')} FROM hub.device d WHERE d.id = target)"
)
"""The columns of a `Placement`; its target's runner version comes with the row (one probe of `device_pkey`)."""


def _placement(row: Sequence[Any]) -> Placement:
    return Placement(*row)


ELIGIBLE_SQL = (
    "SELECT d.id::text, d.vm_class, EXISTS (SELECT 1 FROM hub.work_placement p WHERE p.work_start = %s"
    " AND p.target = d.id AND p.state IN ('refused', 'lost') AND p.ended_at > %s), d.kind FROM hub.device d"
    f" WHERE d.id = ANY(%s::uuid[]) AND {PARTICIPANT_SQL} AND %s = ANY(d.features)"
    f" AND {runner_version.keeps_disks_sql('d')}"
)
"""The devices that may take a placed work VM of the ticket (`eligible`): one statement over the device's primary key
and the ticket's placements (`work_placement_ticket`); a runner that may delete a kept disk is none
(`runner_version.keeps_disks`)."""


def eligible(
    db: Connection, caller: str, devices: Sequence[str], work_start: int, now: datetime, *, org: UUID
) -> tuple[dict[str, str], dict[str, str]]:
    """`device -> vm_class` of the devices of `devices` and the caller a work VM of the ticket may be placed on - the
    caller among them, judged like every other (rule E-92) - and of those left out only by a refusal or loss of this
    ticket within `REFUSAL_HOLD` (judged again after it, never for good): devices that take part in placements of
    `org`, of a known class, that announced `work.placed`, and for a caller that is an own device only own devices
    (module docstring). Empty while the caller itself is no such device. One statement."""
    wanted = sorted({str(item) for item in devices} | {caller})
    rows = db.execute(ELIGIBLE_SQL, (work_start, now - REFUSAL_HOLD, wanted, org, WORK_PLACED)).fetchall()
    kinds = {str(row[0]): row[3] for row in rows}
    if caller not in kinds:
        return {}, {}
    if kinds[caller] != PLATFORM:
        rows = [row for row in rows if row[3] == OWN]
    known = [row for row in rows if row[1] is not None and row[1] in CLASSES]
    held = {str(row[0]): str(row[1]) for row in known if row[2]}
    return {str(row[0]): str(row[1]) for row in known if not row[2]}, held


def ranked(candidates: Iterable[Candidate], now: datetime) -> list[Candidate]:
    """The targets of a placed work VM in the order of a decision (ADR-1452, `scheduler.core.order`): online, at the
    minimum runner version, not an unpaid platform device, with a fresh load score; one with repeated start failures
    after every other one (`failing_last`, point 8 of `scheduler.core`). Never the points of a new session - its room,
    its subscription, model or keys - which a work VM does not need (ADR-1774 section 1)."""
    return failing_last(
        item
        for item in candidates
        if item.online and not item.below_minimum and not item.unpaid and item.load is not None and item.load.fresh(now)
    )


Verdict = tuple[str, str | None]
Figures = tuple[Capacity, disk.Reserved]
"""The caller's capacity and its disk reservations as the judgement of `admit` read them, for `held_back` (ML-16)."""
CLOSED = "closed"
"""The verdict of `admit` on a start whose own device cannot take it now and that no other device could ever take."""


def admit(
    db: Connection,
    task: TaskRow,
    device: UUID,
    *,
    cpus: int,
    seq: int,
    session_id: UUID,
    now: datetime,
    online: int,
    turn: bool,
    unready: bool = False,
    scope: str | None = None,
    since: datetime | None = None,
) -> tuple[Verdict, dict[str, Any] | None, Figures | None]:
    """A start of kind `work` placed on any eligible device (module docstring): the same checks for every device, the
    caller's own among them, in the order of ADR-1452 (`ranked`) - it offers the size in its own class and may take a
    grant beside its open ones (`starts._offering`, "Several grants per device"), has the CPU free, holds the disk of
    the size in its class now (`disk.judge` with every reservation of the hub, its own workgroup's pending session VMs
    included: a work VM is no session placement), and its reported RAM covers the size and everything booked on it
    (`room.has_room` with `booked`, read for every ranked device at once). The first device that passes gets the
    placement (`place`), also the caller's own device: the VM then takes the same placed path as on any other device.

    Without a device now the ticket waits with its reason - `turn` (an older due ticket of the caller), `ineligible` (no
    device may take it: the feature, the keys, the class, or the caller itself takes no part), `refused` (only a device
    held back after its refusal or loss could), `disk` (no eligible device holds the disk now), `busy` (one does, but
    the order of a decision (`ranked`), its grant, CPU or RAM holds it back) - and is judged again after the retry time;
    `impossible` only when no eligible device can ever hold the disk. Nothing of this moves a session or a task.

    `unready`: the caller's own device said with this request that it can start no work VM now (`starts.Request.
    unready`). It is left out like a device that refused the ticket (`REFUSAL_HOLD`), for as long as the ticket's
    requests say so; one without it judges the device like every other again. Where no other device could ever take the
    start the verdict is `CLOSED`: a wait could end only at the caller, whose runner knows the reason and names it.

    The third value: the caller's figures (`Figures`) for the answer's `held_back` (ML-16, `dispatch`), None where the
    judgement read none of them (`turn`, or a caller that is no candidate of the task's workgroup).

    `scope`: what the VM is for as the request names it (`starts.Request.scope`), kept with the placement (`place`).
    The test VM of a `test.run` has to leave free what the hub keeps for the measuring runs on a device
    (`agent_hub.measuring.share`), until its ticket waited for `share.WAITED` from `since`, its creation."""
    from agent_hub.capacity import starts  # noqa: PLC0415 - starts calls this module from its dispatch

    caller = str(device)
    if turn:
        return ("waiting", starts.TURN), None, None
    # the disk reservations of this judgement, each device's read once (V23 of the hub call inventory): the caller
    # holds the placement lock already, under which every promise of disk is written, so the candidates' read decides
    # (#1855, ADR-1452) and their refresh and the judgement of the disk below take it
    reads = disk.Reads(db, now)
    candidates = load.candidates(db, task.wg_id, now, online, reads=reads)
    # the caller's own figures: `load.candidates` read the reservations of every candidate into `reads`, so this reads
    # nothing again (ADR-1191)
    mine = next((item for item in candidates if item.device_id == caller), None)
    figures = None if mine is None else (mine.capacity, reads.of([caller]).get(caller, disk.NONE))
    classes, held = eligible(db, caller, [item.device_id for item in candidates], seq, now, org=task.org_id)
    if unready:  # it is no candidate, neither now nor as the device a wait could end at
        classes.pop(caller, None)
        held.pop(caller, None)
    sized = {
        item.device_id: cls
        for item in candidates
        if (cls := classes.get(item.device_id)) is not None and cpus in CLASSES[cls].cpus
    }
    if not sized:
        wanted = any(cpus in CLASSES[cls].cpus for cls in held.values())
        if unready and not wanted:
            return (CLOSED, INELIGIBLE), None, figures
        return ("waiting", starts.REFUSED if wanted else INELIGIBLE), None, figures
    offering = starts._offering(db, list(sized), cpus, now)
    # the occupancy under the placement lock (the caller holds it) and this decision's round, then the reservations
    # whole: a placed work VM must not take the disk a pending session VM of its own workgroup was promised (#1855)
    fresh = load.refreshed(db, [item for item in candidates if item.device_id in sized], reads=reads)
    reserved = reads.of(list(sized))
    sizes: dict[str, tuple[int, int]] = {}
    fits_somewhere = False
    for item in fresh:
        cls = sized[item.device_id]
        target_disk = disk.clone_mib(item.capacity, disk.need_mib(cpus, cls))
        if disk.judge(item.capacity, target_disk, reserved=reserved.get(item.device_id, disk.NONE)) != disk.FITS:
            continue
        fits_somewhere = True
        if item.device_id in offering and not item.cpu_short(cpus):
            sizes[item.device_id] = (memory_mib(cpus, cls), target_disk)
    order_ = ranked([item for item in fresh if item.device_id in sizes], now)
    bookings = booked(db, [item.device_id for item in order_], now)
    spare = share.kept(db, now, online, since=since) if order_ and scope == starts.TEST_VM_SCOPE else {}
    for item in order_:
        need, target_disk = sizes[item.device_id]
        if not room.has_room(item, need, bookings[item.device_id]):
            continue
        promised = bookings[item.device_id]
        if not share.leaves(spare, item.device_id, item.capacity, item.reserved, need, booked=promised):
            continue
        found = place(
            db,
            work_start=seq,
            session_id=session_id,
            task_id=task.id,
            source=caller,
            target=item.device_id,
            cpus=cpus,
            memory_mib=need,
            disk_mib=target_disk,
            now=now,
            scope=scope,
        )
        return ("placed", None), answer(found), figures
    judged = {**sized, **{key: cls for key, cls in held.items() if cpus in CLASSES[cls].cpus}}
    ever = {
        item.device_id
        for item in candidates
        if item.device_id in judged
        and disk.judge(item.capacity, disk.need_mib(cpus, judged[item.device_id])) != disk.NEVER
    }
    if not ever:  # with `unready` the caller was not judged, so nothing is said of it
        return (CLOSED if unready else starts.IMPOSSIBLE, starts.DISK), None, figures
    held_only = not fits_somewhere and ever <= set(held)
    verdict = starts.REFUSED if held_only else starts.BUSY if fits_somewhere else starts.DISK
    return ("waiting", verdict), None, figures


def place(
    db: Connection,
    *,
    work_start: int,
    session_id: UUID,
    task_id: UUID,
    source: str,
    target: str,
    cpus: int,
    memory_mib: int,
    disk_mib: int,
    now: datetime,
    scope: str | None = None,
) -> Placement:
    """Record a placement of the ticket on `target` and grant the ticket there (module docstring). The caller holds the
    placement lock and the ticket's row. Two statements.

    `scope` is what the VM is for as the request that placed it names it (`starts.Request.scope`, None: not named), kept
    with the placement for the target's orders (`orders`, module docstring "What the VM is for"); every placement of
    the ticket keeps the word of the request that made it.

    The grant names the target, which books its RAM there (`room.booked_many`, `occupancy.COUNTS`), but sets no
    `granted_at`, as `agent_hub.runplace.store.place` does: `diskroom.RESERVED_SQL` counts a ticket's `granted_at` on
    its caller, where the VM of a placement does not run, and counts the disk of a live placement on its target instead
    (`hub.work_placement.created_at` by `work_placement_target`)."""
    placement_id = UUID(ids.uuid7())
    expires = now + ATTEMPT_LEASE
    db.execute(
        "INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib,"
        " disk_mib, state, created_at, expires_at, scope)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'placed', %s, %s, %s)",
        (
            *(placement_id, work_start, session_id, task_id, source, target, cpus, memory_mib, disk_mib),
            *(now, expires, scope),
        ),
    )
    db.execute(
        "UPDATE hub.work_start SET target = %s, granted_at = NULL, memory_mib = %s, disk_mib = %s, reason = NULL,"
        " held = NULL, expires_at = %s WHERE seq = %s",
        (target, memory_mib, disk_mib, expires, work_start),
    )
    return Placement(
        placement_id, work_start, session_id, task_id, UUID(source), UUID(target), cpus, "placed", expires, None
    )


def answer(found: Placement) -> dict[str, Any]:
    """The source's answer of a ticket whose work VM is placed (on any device, the caller's own included):
    contracts/api/device-work-start.response.json, the answer `placed` of the kind `work`."""
    return _placed(found.id, found.target, found.state, None)


def _placed(placement_id: object, target: object, state: str, reason: str | None) -> dict[str, Any]:
    return {
        "state": "placed",
        "placement_id": str(placement_id),
        "device_id": str(target),
        "placement_state": state,
        "reason": reason,
    }


def source_of(db: Connection, placement_id: UUID) -> UUID:
    """The source device of a placement (one statement over the primary key; the caller found it already)."""
    row = db.execute("SELECT source FROM hub.work_placement WHERE id = %s", (placement_id,)).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def live(db: Connection, work_start: int, *, locked: bool = True) -> Placement | None:
    """The ticket's live placement, locked unless `locked` is false, None without one (one statement,
    `work_placement_live`)."""
    row = db.execute(
        f"SELECT {_COLUMNS} FROM hub.work_placement WHERE work_start = %s"
        f" AND state IN ('placed', 'accepted', 'running'){' FOR UPDATE' if locked else ''}",
        (work_start,),
    ).fetchone()
    return None if row is None else _placement(row)


def stands(found: Placement, now: datetime) -> bool:
    """Whether the live placement stands at `now`, so `settle` writes nothing: its lease holds, its VM may start on its
    target, and a resume is within `RESUME_WITHIN`. No statement."""
    if found.withheld or lapsed(found.expires_at, now):
        return False
    return found.kept_until is None or (found.resumed_at is not None and now < found.resumed_at + RESUME_WITHIN)


def settle(db: Connection, found: Placement, now: datetime) -> Placement | None:
    """The live placement as it stands at `now`: one whose lease ran out ends `lost` (before its start the ticket's
    grant goes back, so the next poll places the start again; while running the VM is lost and its ticket stays
    closed). A resume whose lease ran out, or that took longer than `RESUME_WITHIN`, is `stopped` again. A placement
    whose VM may not start on its target any more (`Placement.withheld`) is over as well: a first start ends
    `cancelled` with `WITHDRAWN` and its grant goes back, a resume is `stopped` again with `TARGET_OUTDATED`. Returns
    it while it lives."""
    silent = lapsed(found.expires_at, now)
    if found.kept_until is not None:
        assert found.resumed_at is not None  # a live placement with `kept_until` is a resume
        if not found.withheld and not silent and now < found.resumed_at + RESUME_WITHIN:
            return found
        why = TARGET_OUTDATED if found.withheld else REASON_LOST if silent else START_TIMEOUT
        _stopped(db, found.id, found.kept_until, why)
        return None
    if found.withheld:  # before the lease: the device neither refused nor lost it, so nothing holds it back later
        _end(db, found.id, "cancelled", WITHDRAWN, now)
        _give_back(db, found.work_start, now)
        return None
    if not silent:
        return found
    _end(db, found.id, "lost", REASON_LOST, now)
    if found.state != "running":
        _give_back(db, found.work_start, now)
    return None


STARTED_SQL = (
    "SELECT id, target, state, reason FROM hub.work_placement WHERE work_start = %(seq)s"
    " AND started_at IS NOT NULL ORDER BY created_at DESC LIMIT 1"
)
"""The newest placement of a ticket that started (`closed_answer`)."""


def closed_answer(db: Connection, work_start: int) -> dict[str, Any] | None:
    """The answer of a closed ticket whose VM started on a placement: its newest placement that started (running, or
    how it ended), so the source records the target with its VM; None without one (one statement)."""
    row = db.execute(STARTED_SQL, {"seq": work_start}).fetchone()
    if row is None:
        return None
    return _placed(row[0], row[1], str(row[2]), row[3])


def closed_poll(db: Connection, work_start: int, now: datetime) -> dict[str, Any]:
    """The answer to a poll of a closed ticket (the caller holds its row): its live placement is settled first - a
    running VM whose target fell silent past its lease ends `lost` here, as on the poll of an open ticket, since its
    target's reports no longer come - then the placement that started answers (`closed_answer`), else `closed`. Two
    statements, three when a lease ran out."""
    found = live(db, work_start)
    if found is not None:
        settle(db, found, now)
    return closed_answer(db, work_start) or {"state": "closed"}


def _give_back(db: Connection, work_start: int, now: datetime) -> None:
    """The open ticket of a placement that ended before its start waits again. The backstop never counts the time before
    (`starts.counted`): the ticket held a place until now, however long the placement lived."""
    db.execute(
        "UPDATE hub.work_start SET target = NULL, granted_at = NULL, retry_at = %s, reason = 'refused',"
        " held = NULL, rollout_at = %s WHERE seq = %s AND closed_at IS NULL",
        (now, now, work_start),
    )


def _end(db: Connection, placement_id: UUID, state: str, reason: str | None, now: datetime) -> bool:
    row = db.execute(
        "UPDATE hub.work_placement SET state = %s, reason = %s, ended_at = %s"
        " WHERE id = %s AND state IN ('placed', 'accepted', 'running', 'stopped') RETURNING id",
        (state, reason, now, placement_id),
    ).fetchone()
    return row is not None


def _stopped(db: Connection, placement_id: UUID, kept_until: datetime, reason: str | None) -> None:
    """The placement, whose row the caller holds, is `stopped` and its disk kept until `kept_until`."""
    db.execute(
        "UPDATE hub.work_placement SET state = 'stopped', kept_until = %s, reason = %s WHERE id = %s",
        (kept_until, reason, placement_id),
    )


def _locked(db: Connection, placement_id: UUID) -> Placement | None:
    """The placement after its ticket's row, both locked: the one lock order of this module (the ticket first, then
    its placement; `dispatch`, `close`, `withdraw`), so a report or a cancel that meets a poll or a close of the same
    ticket waits for it and never deadlocks with it."""
    db.execute(
        "SELECT 1 FROM hub.work_start WHERE seq = (SELECT work_start FROM hub.work_placement WHERE id = %s) FOR UPDATE",
        (placement_id,),
    )
    row = db.execute(f"SELECT {_COLUMNS} FROM hub.work_placement WHERE id = %s FOR UPDATE", (placement_id,)).fetchone()
    return None if row is None else _placement(row)


def source_gone(db: Connection, found: Placement, now: datetime) -> str | None:
    """Why the source no longer holds the live placement, None while it does (the hub decides, rule E-76): its task
    closed (`task_closed`), its session ending or ended (`session_ended`), or before the start its ticket's time lapsed
    (`SOURCE_GONE`; the source renews it with every poll). One statement over primary keys."""
    row = db.execute(
        "SELECT w.expires_at, s.state, t.state FROM hub.work_start w JOIN hub.session s ON s.id = w.session_id"
        " JOIN hub.task t ON t.id = s.task_id WHERE w.seq = %s",
        (found.work_start,),
    ).fetchone()
    assert row is not None  # the placement's ticket by its foreign key, the ticket's session and task by theirs
    expires, session_state, task_state = row
    if task_state == "closed":
        return "task_closed"
    if session_state in SESSION_ENDED:
        return "session_ended"
    if found.state != "running" and found.kept_until is None and lapsed(expires, now):
        return SOURCE_GONE  # not for a resume or a stopped VM: their ticket closed at the first start
    return None


def _cancelled(db: Connection, found: Placement, gone: str, now: datetime) -> dict[str, Any]:
    """The live or stopped placement ends because of `gone` (`source_gone`), and its open ticket with it - only one
    whose time lapsed stays open for a source that comes back. The answer to its target's report."""
    _end(db, found.id, "cancelled", gone, now)
    if gone == SOURCE_GONE:
        db.execute(
            "UPDATE hub.work_start SET target = NULL, granted_at = NULL, retry_at = %s, rollout_at = %s WHERE seq = %s"
            " AND closed_at IS NULL",
            (now, now, found.work_start),
        )
    else:
        db.execute(
            "UPDATE hub.work_start SET closed_at = %s, target = NULL WHERE seq = %s AND closed_at IS NULL",
            (now, found.work_start),
        )
    return {"state": "cancelled"}


def report(  # noqa: PLR0911, PLR0912 - each event, and a placement whose source is gone, answers apart
    db: Connection,
    device: UUID,
    *,
    placement_id: UUID,
    event: str,
    now: datetime,
    reason: str | None = None,
    resumed_at: str | None = None,
) -> dict[str, Any]:
    """The target's report of a placement (module docstring): `{state}` after it, with `kept_until` for a stopped one
    (`_told`). `ending` asks for the end of a placement that runs; every other one keeps its state. A report of a
    placement that ended changes nothing and answers its state, so the target deletes the VM; a report of another device
    is `404 not_found`. A stopped placement answers `stopped`, so the target ends the VM and keeps its disk; it ends
    when the target reports the disk gone (`ended`). `stopped` of a running placement stops it as its source's `stop`
    does (module docstring, "A stopped VM keeps its disk"). A report of an older attempt (`resumed_at`, there as well)
    changes nothing and answers `stopped` until the placement ended. A start its target may not begin any more is over
    with this report (`Placement.withheld`, `settle`): a first start answers `cancelled`, a resume `stopped`; only a
    first start the target itself reports `refused` or `ended` ends by that word."""
    if event not in EVENTS:
        raise HubError("request_invalid")
    served(now)
    found = _locked(db, placement_id)
    if found is None or found.target != device:
        raise HubError("not_found")
    if found.state in (*LIVE, STOPPED) and resumed_at != found.attempt:
        return _told(STOPPED, found.kept_until)  # an older attempt: its VM must not run, the newer one stays as it is
    if found.state not in LIVE and (found.state, event) != (STOPPED, "ended"):
        return _told(found.state, found.kept_until)
    gone = source_gone(db, found, now)
    if gone is not None:
        return _cancelled(db, found, gone, now)
    if found.kept_until is not None and event != "ended" and settle(db, found, now) is None:
        return _told(STOPPED, found.kept_until)  # the resume is over: whatever its target did, the VM must not run
    if found.withheld and event not in {"refused", "ended"}:
        settle(db, found, now)
        return {"state": "cancelled"}  # a VM that booted all the same is deleted; no call reached it
    if event == STOPPED:
        if found.state != "running":
            raise HubError("request_invalid")  # a start that is still going on is refused, never stopped
        until = now + timedelta(seconds=keep_seconds(db, found.target))
        _stopped(db, found.id, until, reason)
        return _told(STOPPED, until)
    if event == "ending":
        if found.state != "running":
            return {"state": found.state}  # a start that goes on is refused or stopped, never ended by this
        _end(db, found.id, "ended", reason, now)
        return {"state": "ended"}
    lease = now + ATTEMPT_LEASE
    if event == "accepted":
        if found.state == "placed":
            db.execute(ACCEPTED, {"now": now, "lease": lease, "id": found.id})
            return {"state": "accepted"}
        if found.state == "accepted":
            _renew(db, found.id, lease)
        return {"state": found.state}
    if event == "refused":
        if found.state == "running":
            raise HubError("request_invalid")  # a running VM ends with `ended`, never by a refusal
        if found.kept_until is not None:  # a resume: the disk stays where it is
            _stopped(db, found.id, found.kept_until, reason or "refused")
            return _told(STOPPED, found.kept_until)
        _end(db, found.id, "refused", reason or "refused", now)
        _give_back(db, found.work_start, now)
        return {"state": "refused"}
    if event == "alive":
        _renew(db, found.id, lease)
        return {"state": found.state}
    if event == "started":
        if found.state == "accepted":
            db.execute(STARTED, {"now": now, "lease": lease, "id": found.id, "seq": found.work_start})
            return {"state": "running"}
        if found.state == "running":
            _renew(db, found.id, lease)
            return {"state": "running"}
        raise HubError("request_invalid")  # a VM boots only after its placement was accepted
    _end(db, found.id, "ended", reason, now)  # ended: the target deleted the VM
    if found.state != "running":
        _give_back(db, found.work_start, now)
    return {"state": "ended"}


ACCEPTED = (
    "WITH a AS (UPDATE hub.work_placement SET state = 'accepted', accepted_at = coalesce(accepted_at, %(now)s),"
    " expires_at = %(lease)s"
    " WHERE id = %(id)s AND state = 'placed' RETURNING work_start)"
    " UPDATE hub.work_start w SET target = NULL FROM a WHERE w.seq = a.work_start AND w.closed_at IS NULL"
)
"""`placed` becomes `accepted` and the ticket gives its grant back, in one statement by primary keys; a resume keeps
the time of the first start, as in `STARTED`."""
STARTED = (
    "WITH a AS (UPDATE hub.work_placement SET state = 'running', started_at = coalesce(started_at, %(now)s),"
    " expires_at = %(lease)s, kept_until = NULL"
    " WHERE id = %(id)s AND state = 'accepted' RETURNING work_start)"
    " UPDATE hub.work_start w SET closed_at = %(now)s, target = NULL FROM a"
    " WHERE w.seq = a.work_start AND w.seq = %(seq)s AND w.closed_at IS NULL"
)
"""`accepted` becomes `running` (the VM booted) and the ticket closes, in one statement by primary keys."""


def _renew(db: Connection, placement_id: UUID, lease: datetime) -> None:
    db.execute("UPDATE hub.work_placement SET expires_at = %s WHERE id = %s", (lease, placement_id))


def _told(state: str, kept_until: datetime | None) -> dict[str, Any]:
    """The answer to a report of a placement whose row the caller holds: its state, and while it is `stopped` until when
    the target keeps the disk, which is the only time the target may count by (module docstring)."""
    if state != STOPPED or kept_until is None:
        return {"state": state}
    return {"state": state, "kept_until": format_time(kept_until)}


def _state(db: Connection, placement_id: UUID) -> dict[str, Any]:
    row = db.execute("SELECT state FROM hub.work_placement WHERE id = %s", (placement_id,)).fetchone()
    assert row is not None
    return {"state": str(row[0])}


def cancel(db: Connection, device: UUID, *, placement_id: UUID, reason: str, now: datetime) -> dict[str, Any]:
    """The source ends its placement (the VM's release or stop, the end of its session or task, its restart):
    `cancelled` while it lives and its ticket closed; an ended placement keeps its state. `{state, target}`; the target
    deletes the VM once its orders no longer list the placement."""
    if reason not in REASON_CANCEL:
        raise HubError("request_invalid")
    served(now)
    found = _locked(db, placement_id)
    if found is None or found.source != device:
        raise HubError("not_found")
    if found.state in (*LIVE, STOPPED):
        _end(db, found.id, "cancelled", reason, now)
        db.execute(
            "UPDATE hub.work_start SET closed_at = %s, target = NULL WHERE seq = %s AND closed_at IS NULL",
            (now, found.work_start),
        )
        return {"state": "cancelled", "target": str(found.target)}
    return {**_state(db, found.id), "target": str(found.target)}


TARGET_SQL = (
    "SELECT d.state = 'active' AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %s,"
    f" {runner_version.keeps_disks_sql('d')} AND %s = ANY(d.features)"
    " FROM hub.device d LEFT JOIN hub.device_presence p ON p.device_id = d.id WHERE d.id = %s"
)
"""Whether the hub sees the target online, and whether it may get a placed work VM now: its runner keeps the disks of
placed VMs (`runner_version.KEPT_DISK_VERSION`) and announces `work.placed` (two primary keys)."""
RESUME_SQL = (
    "UPDATE hub.work_placement SET state = 'placed', reason = NULL,"
    " resumed_at = greatest(%s, resumed_at + interval '1 millisecond'), expires_at = %s WHERE id = %s"
)
"""A resume begins; `resumed_at` differs from every earlier one also in the milliseconds the contracts carry."""
GIVEN_UP_SQL = (
    "UPDATE hub.work_placement SET resumed_at = coalesce(resumed_at, created_at) + interval '1 millisecond'"
    " WHERE id = %s"
)
"""The attempt of a stopped placement gets a new name without a resume (module docstring): one millisecond on and not
now, since the room of the VM counts from this time (`agent_hub.scheduler.diskroom`) and nothing starts."""


def _own(
    db: Connection, device: UUID, placement_id: UUID, now: datetime, resumed_at: str | None
) -> tuple[Placement, bool]:
    """The placement of the source `device`, locked and as it stands at `now`, and whether the request may change it.
    The hub judges first what time and the session's end decide (`source_gone`, `settle`, and `EXPIRED` for a stopped
    one whose `kept_until` passed), whatever the request asks; a placement that is over then and a request that means an
    older attempt (`resumed_at`, module docstring) change nothing more. `404 not_found` for every other device;
    `request_invalid` for a live placement whose VM never ran, which is neither stopped nor resumed: its start is given
    up (`close`)."""
    served(now)
    found = _locked(db, placement_id)
    if found is None or found.source != device:
        raise HubError("not_found")
    if found.state not in (*LIVE, STOPPED):
        return found, False
    if not found.started:
        raise HubError("request_invalid")
    gone = source_gone(db, found, now)
    if gone is not None:
        _end(db, found.id, "cancelled", gone, now)
        return found, False
    if found.state in LIVE and settle(db, found, now) is None:
        if found.kept_until is None:
            return found, False  # a running VM whose lease ran out is lost
        found = replace(found, state=STOPPED)
    if found.state == STOPPED and _expired(found, now):
        _end(db, found.id, "cancelled", EXPIRED, now)
        return found, False
    return found, resumed_at == found.attempt


def _expired(found: Placement, now: datetime) -> bool:
    """Whether the time of the kept disk passed: a stopped placement is over then, also before the job
    `workplace.kept` ends it, while a resume that goes on may still reach its VM."""
    return found.kept_until is not None and found.kept_until <= now


def keep_seconds(db: Connection, target: UUID) -> int:
    """How long `target` keeps the disk of a stopped VM (`KEEP_FIELD`): the decision that applies to it, in one
    statement."""
    row = db.execute(decisions.STORED_SQL, (target,)).fetchone()
    assert row is not None  # the placement's target by its foreign key
    stored = decisions.resolve([(str(field), value, int(rank)) for field, value, rank in row[2]])
    return int(str(stored.get(KEEP_FIELD, KEEP_STOPPED_S)))


def stop(
    db: Connection, device: UUID, *, placement_id: UUID, now: datetime, resumed_at: str | None = None
) -> dict[str, Any]:
    """The source stops the VM of its placement and keeps the disk (module docstring, "A stopped VM keeps its disk"):
    the answer of `_kept`. A stop of a resume that does not run yet keeps the time of the first stop, as
    a repeated stop does; once that time passed either ends the placement (`EXPIRED`), since no disk is kept any more.
    A repeated stop gives up every resume that names the attempt of before (`GIVEN_UP_SQL`).
    A VM whose lease ran out is lost, and one that ended keeps its end."""
    found, due = _own(db, device, placement_id, now, resumed_at)
    if due and _expired(found, now):  # a resume the source gives up: `_own` ended a stopped one
        _end(db, found.id, "cancelled", EXPIRED, now)
    elif due and found.state in LIVE:
        until = found.kept_until or now + timedelta(seconds=keep_seconds(db, found.target))
        _stopped(db, found.id, until, None)
    elif due and found.state == STOPPED:
        db.execute(GIVEN_UP_SQL, (found.id,))
    return _kept(db, found)


def resume(
    db: Connection,
    device: UUID,
    *,
    placement_id: UUID,
    now: datetime,
    online: int,
    switched_on: bool,
    resumed_at: str | None = None,
) -> dict[str, Any]:
    """The source needs the VM of its stopped placement again (module docstring, "A stopped VM keeps its disk"): the
    answer of `_kept`. `placed`: the target was asked to start the kept disk, and the source polls its closed ticket for
    `running` or, when it was refused, `stopped` with the reason. `stopped` with `TARGET_OFFLINE` or `TARGET_OUTDATED`:
    the target can start nothing now and nothing changed. Every other state is an end; the source has no VM any more and
    its next start is a new ticket. A placement that already runs or is being resumed answers as it is."""
    found, due = _own(db, device, placement_id, now, resumed_at)
    if not due or found.state != STOPPED:
        return _kept(db, found)
    if not switched_on:
        _end(db, found.id, "cancelled", SWITCHED_OFF, now)
    else:
        seen, able = db.execute(TARGET_SQL, (load.online_after(now, online), WORK_PLACED, found.target)).fetchone()
        if not (seen and able):
            return {**_kept(db, found), "reason": TARGET_OUTDATED if seen else TARGET_OFFLINE}
        db.execute(RESUME_SQL, (now, now + ATTEMPT_LEASE, found.id))
    return _kept(db, found)


def _kept(db: Connection, found: Placement) -> dict[str, Any]:
    """The answer of `stop` and `resume`, `{state, kept_until, reason, resumed_at, target}`: the placement as it stands
    after them."""
    state, kept_until, reason, resumed_at = db.execute(
        "SELECT state, kept_until, reason, resumed_at FROM hub.work_placement WHERE id = %s", (found.id,)
    ).fetchone()
    return {
        "state": str(state),
        "kept_until": None if kept_until is None else format_time(kept_until),
        "reason": reason,
        "resumed_at": None if resumed_at is None else format_time(resumed_at),
        "target": str(found.target),
    }


HELD = "p.state IN ('placed', 'accepted', 'running', 'stopped') AND (p.state = 'running' OR p.kept_until IS NOT NULL)"
"""The placements `p` the source must name in its report (`held`): a running or stopped VM and one it resumes."""
HELD_SQL = (
    "SELECT p.id, p.id = ANY(%(held)s::uuid[]), p.missing_since IS NULL"
    " FROM hub.work_placement p JOIN hub.work_start w ON w.seq = p.work_start"
    f" WHERE p.source = %(source)s AND {HELD} AND CASE WHEN p.id = ANY(%(held)s::uuid[])"
    " THEN p.missing_since IS NOT NULL ELSE p.missing_since IS NULL OR p.missing_since <= %(due)s END"
    " ORDER BY w.seq LIMIT %(step)s FOR UPDATE OF w SKIP LOCKED"
)
"""The placements of a source its report changes (`held`), each with whether the report names it and whether it
is unmarked, their tickets locked: read from the live placements (the partial indexes `work_placement_live` and
`work_placement_target`; the planner chooses) and the tickets' primary key."""
NAMED_AGAIN = (
    "UPDATE hub.work_placement SET missing_since = NULL WHERE id = ANY(%(ids)s::uuid[]) AND missing_since IS NOT NULL"
)
MISSING = (
    "UPDATE hub.work_placement p SET missing_since = %(now)s"
    f" WHERE p.id = ANY(%(ids)s::uuid[]) AND {HELD} AND p.missing_since IS NULL"
)
FORGOTTEN = (
    "UPDATE hub.work_placement p SET state = 'cancelled', reason = %(reason)s, ended_at = %(now)s"
    f" WHERE p.id = ANY(%(ids)s::uuid[]) AND {HELD} AND p.missing_since <= %(due)s RETURNING p.id, p.target"
)


def held(db: Connection, device: UUID, *, placements: Sequence[UUID], now: datetime) -> list[tuple[str, UUID]]:
    """The source's report of every placement it holds (module docstring, "A placement never outlives its source's
    record"): `(placement, target)` of those this report ended. A placement of the source with a VM or a kept disk
    (`HELD`) the report does not name is marked (`missing_since`); one that is marked for `FORGOTTEN_AFTER` ends; one it
    names again loses its mark. A placement that never ran is not judged here: its ticket's time ends it
    (`source_gone`). A placement of another source is never read, whatever the report names.

    One statement while nothing changes, at most three more. The tickets first, then their placements, as everywhere in
    this module (`_locked`), and a ticket another transaction holds is left to the next report: the report never waits
    for a row and never deadlocks. The ticket of a placement whose VM ran is closed already.

    So a marked placement that is named while its ticket is held keeps its mark until a later report names it, and one
    that misses it before that ends it. Accepted: whoever holds the ticket holds the placement's row as well, so
    clearing the mark would wait for it, and a source names every placement of its store, so it leaves out none it
    still holds."""
    served(now)
    due = now - FORGOTTEN_AFTER
    found = db.execute(HELD_SQL, {"held": list(placements), "source": device, "due": due, "step": HELD_STEP}).fetchall()
    again = [row[0] for row in found if row[1]]
    missing = [row[0] for row in found if not row[1] and row[2]]
    forgotten = [row[0] for row in found if not row[1] and not row[2]]
    if again:
        db.execute(NAMED_AGAIN, {"ids": again})
    if missing:
        db.execute(MISSING, {"ids": missing, "now": now})
    if not forgotten:
        return []
    ended = db.execute(FORGOTTEN, {"ids": forgotten, "now": now, "due": due, "reason": SOURCE_FORGOT}).fetchall()
    return [(str(row[0]), UUID(str(row[1]))) for row in ended]


STANDING_SQL = (
    "SELECT p.id, p.state, p.reason, p.expires_at FROM hub.work_placement p"
    " JOIN hub.session s ON s.id = p.session_id JOIN hub.task t ON t.id = s.task_id"
    " WHERE p.id = ANY(%s::uuid[]) AND p.source = %s AND p.started_at IS NOT NULL AND p.state <> ALL(%s)"
    " AND s.state <> ALL(%s) AND t.state <> 'closed'"
)
"""The placements of a source whose word needs no judgement (`standing`): their VM ran once, none starts or resumes now,
and neither the session nor its task is over."""


def standing(db: Connection, device: UUID, *, placements: Sequence[UUID], now: datetime) -> list[dict[str, Any]]:
    """How the named placements of the source `device` stand, each as the poll of its closed ticket answers it
    (`closed_poll`), in one statement for all of them (ADR-1191: the source asked for each one by itself every
    minute). Left out is every placement whose poll judges something or answers no placement, so the source polls that
    one: a VM that starts or resumes (`STARTING`), a running one whose target fell silent past its lease (`settle` ends
    it), one of a session or task that is over, and one the source does not have."""
    if not placements:
        return []
    values = (list(placements), device, list(STARTING), list(runplace.SESSION_ENDED))
    rows = db.execute(STANDING_SQL, values).fetchall()
    return [
        {
            "placement_id": str(row[0]),
            "placement_state": str(row[1]),
            "reason": None if row[1] == "running" else row[2],
        }
        for row in rows
        if row[1] != "running" or not lapsed(row[3], now)
    ]


# -- the source's ticket (`agent_hub.capacity.starts.dispatch`) --------------------------------------------------------


PEEK_SQL = (
    "SELECT w.closed_at IS NOT NULL, w.retry_at > %s, EXISTS (SELECT 1 FROM hub.work_placement p"
    " WHERE p.work_start = w.seq AND p.state IN ('placed', 'accepted', 'running')), w.seq, w.cpus"
    " FROM hub.work_start w WHERE w.session_id = %s AND w.ticket = %s AND w.caller = %s AND w.kind = %s"
)
"""The unlocked read of a placed work ticket (`unjudged`): closed, before its retry time, with a live placement (the
ticket's unique key and the unique index `work_placement_live`), and its cores."""
_LIVE_COLUMNS = ", ".join(f"c{number}" for number in range(len(fields(Placement))))
CLOSED_STAND_SQL = (
    "SELECT s.state, t.state, a.id, a.target, a.state, a.reason, "
    + ", ".join(f"l.{name}" for name in _LIVE_COLUMNS.split(", "))
    + " FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    f" LEFT JOIN LATERAL (SELECT {_COLUMNS} FROM hub.work_placement WHERE work_start = %(seq)s"
    f" AND state IN ('placed', 'accepted', 'running')) l({_LIVE_COLUMNS}) ON true"
    f" LEFT JOIN LATERAL ({STARTED_SQL}) a ON true WHERE s.id = %(session)s"
)
"""What the unlocked poll of a closed ticket decides by and answers, in one statement and so of one moment
(`_standing_closed`): the states of its session and task, its placement that started (`STARTED_SQL`) and its live one
(`live`)."""
TICKET_SQL = (
    "SELECT seq, cpus, closed_at, retry_at, created_at FROM hub.work_start"
    " WHERE session_id = %s AND ticket = %s AND caller = %s AND kind = %s FOR UPDATE SKIP LOCKED"
)
LIVE_WORK_PLACEMENT = (
    "NOT EXISTS (SELECT 1 FROM hub.work_placement p WHERE p.work_start = w.seq"
    " AND p.state IN ('placed', 'accepted', 'running'))"
)
"""Leaves out a ticket of `hub.work_start` (alias `w`) whose work VM is placed (ML-18): from `accepted` on it holds no
grant (`ACCEPTED`) while its VM boots on the target, so it is no waiting start of its caller (`starts.waiting`) and
holds no turn of it (`starts.AHEAD`, which `dispatch` reads as well) - as `starts.NOT_PLACED_RUN` for a placed run.
One probe of `work_placement_live` per ticket it is asked for."""


def sizes(cpus: int) -> tuple[int, int]:
    """The RAM and disk a ticket records before it is placed: the largest of the sizes of `cpus` cores among the classes
    that offer them (the target's class decides once it is placed, `place`); `request_invalid` without such a class."""
    found = [name for name, cls in CLASSES.items() if cpus in cls.cpus]
    if not found:
        raise HubError("request_invalid")
    return max(memory_mib(cpus, name) for name in found), max(disk.need_mib(cpus, name) for name in found)


def unjudged(  # noqa: PLR0911 - a new, due, ended, answered and held ticket answer apart
    db: Connection, device: UUID, req: Any, now: datetime, *, task_id: UUID
) -> dict[str, Any] | None:
    """The answer to a poll of a placed work ticket that places nothing, without the placement lock (the module
    docstring of `agent_hub.capacity.starts`, "Without the placement lock"), or None when it is to be judged: a closed
    ticket answers its placement, a ticket with a live placement that placement (its lease settled, the ticket's time
    renewed), a ticket before its retry time its wait. A new ticket and an open one without a live placement whose
    retry time passed go to the judged path; one that became due after the unlocked read is handed over the same way,
    after the savepoint is rolled back: the hub's worker judges it (`agent_hub.capacity.later`). While another
    transaction holds the ticket's row (a report, a judgement) its placement is answered as an unlocked read finds
    it, under the task's and the session's rows and only to a request of the ticket's cores (`starts.same`);
    `starts.Ended` when the session is over then, the placement waits to be settled (its lease ran out, or it is
    `withheld`), or one of those two rows is held as well and the placement lives.

    A closed ticket answers its placement for every session that has not ended, a suspended one as well: another
    session of the task may use the VM meanwhile, and its device asks with the ticket of the session that requested it.
    Only that session's own device reads it (`starts._owner`), by the session, the ticket and the caller together.

    The source asks for a closed ticket again and again while its VM runs. As long as nothing is to be written - the
    session is not over and the live placement stands (`stands`), or none lives - that poll takes no savepoint and no
    row lock (`_standing_closed`): a closed ticket never opens again, so what its one statement reads is what the
    locked path would answer at that moment."""
    from agent_hub.capacity import starts  # noqa: PLC0415 - starts calls this module from its dispatch

    if req.action != "poll":
        return None
    key = (req.session_id, req.ticket, device, req.kind)
    peek = db.execute(PEEK_SQL, (now, *key)).fetchone()
    if peek is None:
        return None
    closed, early, placed, seq, cpus = peek
    if not (closed or early or placed):
        return None
    if closed:
        told = _standing_closed(db, req, seq, now)
        if told is not None:
            starts.same(req, cpus=cpus)
            return told

    def unlocked(met: starts.Held, *, owned: bool) -> dict[str, Any]:
        """The ticket as an unlocked read finds it; `owned`: this transaction holds the task and the session."""
        starts.same(req, cpus=cpus)
        found = live(db, seq, locked=False)
        if found is not None and (not owned or found.withheld or lapsed(found.expires_at, now)):
            raise starts.Ended from met
        if found is not None:
            return answer(found)
        return closed_answer(db, seq) or {"state": "closed" if closed else "waiting"}

    try:
        with db.transaction():
            task, session = starts._lock_owner(db, device, req, task_id)
            _task_id, state, task_state, _depth, _moved, _held = session
            if starts.over(req.kind, state=state, task_state=task_state):
                return starts.close_ended(db, key, now)
            try:
                return dispatch(db, device, req, now, 0, task=task, key=key, effects=None, judge=False)
            except starts.Held as met:  # the ticket's row, tried before any write
                return unlocked(met, owned=True)
    except starts._Judge:
        return None
    except starts.Ended:
        raise
    except starts.Held as met:  # the task's or the session's row
        return unlocked(met, owned=False)


def _standing_closed(db: Connection, req: Any, seq: int, now: datetime) -> dict[str, Any] | None:
    """`closed_poll` without a lock and from one statement (`CLOSED_STAND_SQL`), so the answer is one the ticket had at
    that moment; None when the session is over or the live placement does not stand (`stands`), which the locked path
    writes down."""
    from agent_hub.capacity import starts  # noqa: PLC0415 - starts calls this module from its dispatch

    row = db.execute(CLOSED_STAND_SQL, {"seq": seq, "session": req.session_id}).fetchone()
    if row is None or starts.over(req.kind, state=str(row[0]), task_state=str(row[1])):
        return None
    served(now)  # a sign of a device, as every poll of a placed start
    if row[6] is not None and not stands(_placement(row[6:]), now):
        return None
    return {"state": "closed"} if row[2] is None else _placed(row[2], row[3], str(row[4]), row[5])


def close(db: Connection, seq: int, now: datetime) -> None:
    """End the caller's own ticket `seq`, when it is open, and its placement that has not started (the source gave the
    start up): the target deletes the VM once its orders no longer list it. A placement that runs is ended by the VM's
    release (`cancel`), never by the close of a ticket that closed at its start.

    Lock order: the ticket's row first, then its placement by `work_start`, as everywhere in this module (`_locked`,
    `dispatch`, `withdraw`), so a close never deadlocks with a report or a cancel of the same placement. The caller
    holds the ticket's row already, taken by a statement of its own (`agent_hub.capacity.starts._close`): a statement
    that waits for the row reads the placements as of its own start, so it would miss one the holder of the row has
    just made. One statement here (`CLOSE_SQL`, which also tells whether an unstarted placement lives), and a second
    (`WITHDRAW_SQL`) only then."""
    row = db.execute(CLOSE_SQL, (now, seq)).fetchone()
    if row is not None and row[0]:
        db.execute(WITHDRAW_SQL, ("released", now, seq))


CLOSE_SQL = (
    "UPDATE hub.work_start SET closed_at = %s, target = NULL WHERE seq = %s AND closed_at IS NULL"
    " RETURNING EXISTS (SELECT 1 FROM hub.work_placement p"
    " WHERE p.work_start = seq AND p.state IN ('placed', 'accepted'))"
)
"""The close of the open ticket whose row the caller holds, and whether it has a placement that has not started
(`work_placement_live`)."""
WITHDRAW_SQL = (
    "UPDATE hub.work_placement SET state = 'cancelled', reason = %s, ended_at = %s WHERE work_start = %s"
    " AND state IN ('placed', 'accepted')"
)
"""The ticket's placement that has not started ends `cancelled` with its reason (`work_placement_live`); the caller
holds the ticket's row."""


WITHDRAWN = "withdrawn"
"""The reason of a placement ended before its start because the hub no longer places its start: the switch
`work_vm_anywhere` went off, its source no longer takes part (`anywhere`, `withdraw`), or its target's runner fell below
the version (`settle`)."""


def withdraw(db: Connection, work_start: int, now: datetime) -> None:
    """The ticket's live placement that has not started ends `cancelled` with `WITHDRAWN` (the caller of
    `agent_hub.capacity.starts.dispatch` judges the ticket anew on the path of today's answers, holding its row): the
    target's orders no longer list it, its next report answers `cancelled`, and it deletes the VM. A running placement
    has a closed ticket and never comes here. One statement over `work_placement_live`."""
    db.execute(WITHDRAW_SQL, (WITHDRAWN, now, work_start))


def dispatch(  # noqa: PLR0911 - closed, placed, waiting, ended and unjudged tickets answer apart
    db: Connection,
    device: UUID,
    req: Any,
    now: datetime,
    online: int,
    *,
    task: TaskRow,
    key: tuple[Any, ...],
    effects: Any,
    judge: bool = True,
) -> dict[str, Any]:
    """The admission of a placed work start (module docstring). With `judge` False (`unjudged`, without the placement
    lock) it answers only what places nothing and raises `starts._Judge` where a judgement is due. A refusal of the
    caller (`refuse`) is no word on a placement - only its target refuses one - and is taken as a poll."""
    from agent_hub.capacity import starts  # noqa: PLC0415 - starts calls this module from its dispatch

    served(now)
    need, disk_need = sizes(req.cpus)
    row = starts.ticket(db, TICKET_SQL, key)
    if row is None:
        if req.action == "close":
            return {"state": "closed"}
        assert judge  # a new ticket comes only through the judged path (`unjudged` read no row)
        seq, row = starts.first(db, req, key, TICKET_SQL, need=need, disk_need=disk_need, now=now)
        retry, created = now, now
    if row is not None:
        seq, cpus, closed, retry, created = row
        if cpus != req.cpus:
            raise HubError("request_invalid")
        if closed is not None:
            return closed_poll(db, seq, now)  # its running placement settled first: a silent target's VM ends `lost`
        found = live(db, seq)
        if found is not None and settle(db, found, now) is not None:
            db.execute("UPDATE hub.work_start SET expires_at = %s WHERE seq = %s", (now + ATTEMPT_LEASE, seq))
            return answer(found)
    # no live placement: whatever target the row still names (a lapsed placement) is void
    db.execute(
        "UPDATE hub.work_start SET target = NULL, granted_at = NULL, expires_at = %s WHERE seq = %s",
        (now + starts.LEASE, seq),
    )
    if retry > now:
        return {"state": "waiting"}
    if not judge:
        raise starts._Judge
    ahead = db.execute(starts.AHEAD, (seq, device, now, now - starts.RETRY, now, starts.DISK)).fetchone()
    (result, reason), placed, figures = admit(
        db,
        task,
        device,
        cpus=req.cpus,
        seq=seq,
        session_id=req.session_id,
        now=now,
        online=online,
        turn=ahead is not None,
        unready=req.unready is not None,
        scope=req.scope,
        since=created,
    )
    if placed is not None:
        db.execute(
            f"UPDATE hub.work_start SET retry_at = %s, {starts.COUNTED_SQL} WHERE seq = %s",
            (now + starts.RETRY, starts.counted(None, now, now), seq),
        )
        if effects is not None:
            effects.hint(placed["device_id"], "reconcile", {})  # the target learns of it at once, after the commit
        return placed
    # without a placement no other device had room for the start now: nothing waits for the session's device alone
    assert reason is not None  # `admit` names a reason with every verdict but a placement
    why = _held(reason, figures, cpus=req.cpus, memory_mib=need, disk_mib=disk_need)
    held = kept_figures(why, now)
    if result in (CLOSED, starts.IMPOSSIBLE):
        ended = {"state": CLOSED} if result == CLOSED else starts.impossible(None, disk_need, req.cpus)
        return starts._end(db, seq, reason, ended, now, elsewhere=False, held=held)
    rollout, counted_from = starts._rollout(db, seq, created, now)
    if reason in starts.BOUNDED and now - counted_from >= starts.BACKSTOP:
        answered = starts.waited(None, disk_need, req.cpus, now - counted_from, reason)
        return starts._end(db, seq, reason, answered, now, elsewhere=False, held=held)
    db.execute(
        f"UPDATE hub.work_start SET retry_at = %s, reason = %s, {starts.COUNTED_SQL}, {starts.ELSEWHERE_SQL},"
        f" {starts.HELD_SQL} WHERE seq = %s",
        (now + starts.RETRY, reason, starts.counted(reason, counted_from, now), False, False, held, seq),
    )
    return {"state": "waiting", **rollout, "held_back": why}


def _held(reason: str, figures: Figures | None, *, cpus: int, memory_mib: int, disk_mib: int) -> dict[str, Any]:
    """The added field `held_back` of a judged `waiting` (ML-16, `agent_hub.capacity.held`): why it waits, judged over
    every eligible device (`anywhere`), with the caller's figures that `admit` read, so nothing is read again
    (ADR-1191). The ticket keeps the figures of every judgement without a placement (`held.kept`)."""
    capacity, reserved = figures or (None, disk.NONE)
    return held_back(
        reason, capacity, cpus=cpus, memory_mib=memory_mib, disk_mib=disk_mib, reserved=reserved, anywhere=True
    )


ORDERS_SQL = (
    "SELECT p.id, p.session_id, p.task_id, t.org_id, t.wg_id, p.source, p.cpus, p.state, p.expires_at, p.kept_until,"
    " p.resumed_at, p.scope"
    " FROM hub.work_placement p JOIN hub.task t ON t.id = p.task_id"
    " WHERE p.target = %s AND p.state IN ('placed', 'accepted', 'running', 'stopped') ORDER BY p.created_at, p.id"
)
"""`work_placements` of a target's desired state: its live and stopped placements by `work_placement_target`."""


def orders_read(device: UUID) -> Read:
    """The read of `orders`."""
    return Read(ORDERS_SQL, (device,))


def orders(db: Connection, device: UUID) -> list[dict[str, Any]] | None:
    """`work_placements` of the device's desired state, None for a device that did not announce `work.placed`: its live
    and stopped placements with what it needs to hold the VM - the source to serve and to read the call key from, the
    session and task the VM is billed to, the cores, what the VM is for where its source named it (`scope`, module
    docstring "What the VM is for"); never a command, a workspace or a credential. `kept_until` is there
    only while the disk is kept: the VM is stopped, or its start resumes that disk and never makes a new one.
    `resumed_at` is there from the first resume on; the target's reports name it (module docstring). A device whose
    runner is below the version or unknown gets no start (module docstring, "The runner version"): a first one is left
    out, a resume is listed `stopped`. This read writes nothing; the next request or report settles them. The version
    comes with the features, so no statement is added."""
    features, version = features_and_version(db, device)
    if WORK_PLACED not in features:
        return None
    keeps = runner_version.keeps_disks(version)
    return [
        {
            "placement_id": str(row[0]),
            "session_id": str(row[1]),
            "task_id": str(row[2]),
            "org_id": str(row[3]),
            "wg_id": str(row[4]),
            "source": str(row[5]),
            "cpus": int(row[6]),
            "state": str(row[7]) if keeps or row[7] not in STARTING else STOPPED,
            "expires_at": format_time(row[8]),
            **({} if row[9] is None else {"kept_until": format_time(row[9])}),
            **({} if row[10] is None else {"resumed_at": format_time(row[10])}),
            **({} if row[11] is None else {"scope": str(row[11])}),
        }
        for row in kept.rows(db, orders_read(device))
        if keeps or row[7] not in STARTING or row[9] is not None
    ]
