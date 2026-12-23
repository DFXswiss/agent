# ADR-539: Runner VMs never run out of disk, and a VM short of disk takes no session

Status: Accepted (2026-12-03)
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the checkpoint limit (`CONTEXT_WORKSPACE_MIB`) is the hub's `context.workspace_mib` and the idle time of a session VM (`VM_IDLE_SECONDS`) the hub's `idle.vm_s`, sent in the device state's `decisions`.

- [KONZEPT](../KONZEPT.md): [§3](../KONZEPT.md#k-3), [Idee 39](../KONZEPT.md#k-idee-39), [Idee 40](../KONZEPT.md#k-idee-40)
- Deviates from DESIGN.md: no
- Summary: The placement measures the free disk of a running workgroup VM next to its RAM and load and passes a VM below `VM_DISK_FREE_MIN_MIB` (5 GiB) over as `disk`, with an alert;
  the guest removes an ended session's directories an hour after the host got its final state and sooner under disk pressure, oldest first and never live data or data the host can still save, so a full VM frees itself and takes sessions again; 20 GiB per VM stays right

## Context

The incident of 2026-12-03 (record: [decisions/DISK-FULL.md](../decisions/DISK-FULL.md)):

- From about 14:00 local time 102 session starts and resumes on one platform device failed with `sandbox_failed`, all
  on one workgroup VM (golden 2.1.330-0.33.0, up about 7 h, disk 20 GiB) whose root file system was 100 % full
  (0 bytes free); on a second device 14 more on one VM of the same golden, also full.
  A third VM had 548 KB free,
  one of an older golden 3.4 MB.
  The guest's journal checkpoint failed every 5 s (`OperationalError`) and the context
  exports of the sessions still on the full VM failed with `ENOSPC` in the scratch file they write next to the
  session.
  An operator stopped the storm with `agent-runner vm cordon`.
- `/srv/sessions` held 16 GB in 136 session directories: `stopped` 101 (10.8 GB), `failed` 16 (2.2 GB), `working` 9
  (1.6 GB), `suspended` 7 (0.9 GB), `idle` 2 (0.5 GB) - about 110 MB per ended session.
- The guest kept every ended session 7 days (`RETENTION_SECONDS`, GST-02 no. 21).
  At about 100 sessions per VM and
  day the 7 days are about 75 GB; a VM of 20 GiB was full within hours.
- The placement (`vm.room`, HOT-32) measured RAM and load, not the disk: every new session went to the full VM and
  failed at once.
  The guest reports its root file system in every `GET /v1/metrics` (`disk_used_bytes`,
  `disk_total_bytes`) - also the guests of the old goldens - but nothing read it.

What the 7 days were for: GST-02 chose them before context checkpoints existed (ADR-072).
Since ADR-072 nothing reads
an ended session's directories: a `stopped` or `failed` session never starts again (a new request for it is
`state_conflict`), a later main session of the task restores the task's newest checkpoint into a new sandbox, and
the runner takes the final checkpoint of a main session when the guest reports `stopped` or `failed` (05-runner.md
§6.6).
The host keeps what matters - the checkpoints (`<home>/contexts/`, the hub), the journal records (acknowledged
into the runner's store before the guest prunes them, and stored apart from the session's directory), and the
transcript as `session.output`/`session.tool` events.
[KONZEPT idea 39](../KONZEPT.md#k-idee-39) says the same: at the end the sandbox is freed,
logs, results and context are kept.
The 7 days were a buffer without a reader.

## Decision

### 1. A VM short of disk takes no session that may go elsewhere (runner)

The room of a running workgroup VM (05-runner.md §3.3.1) gets a third resource: the free space of the guest's root
file system (`disk_total_bytes - disk_used_bytes` of the same answer) must be at least `VM_DISK_FREE_MIN_MIB`
(setting, default 5120, 256-1048576; one source, `config.VM_DISK_FREE_MIN_MIB_DEFAULT`).
The guest reports free blocks
including the 5 % ext4 keeps for root (1 GiB of 20), so 5 GiB measured leave the sessions about 4 GiB: room for the
workspaces of the sessions there and of a new task and for the scratch file of a context export.
Below it the VM has
no room whatever its RAM and load (`vm.room.Room.disk_low`); the placement passes it over as `disk`
(`passed_over=<vm>:disk`, `agent_runner_vm_room_checks_total{result="disk"}`), and the log of every room check names
`disk_free_mib=` and, below the minimum, `disk=low`.
This holds for the VMs of every golden, as every guest reports its
disk.

As a preferred VM it is left like a full one (HOT-48), with one difference: a working session of the task ties no new
session to it (`lifecycle._stays`, `disk`) - a new sandbox there fails at once, as on 2026-12-03.
What exists on that
VM alone stays as on a full VM, logged and alerted (`vm_placed_full`): a resumed subagent (it has no checkpoint) and a
resume without a complete checkpoint, because moving them would lose their work.
*Changed by ADR-364 addendum 1: no
session starts on a VM without room any more, so such a resume waits for the disk to be freed (`vm_full`, `runner.alert
vm_full_wait`; `Room.takes_resume` is False below the minimum); a new session leaves the VM in any case, so `_stays`
needs no `disk` flag.*

### 2. The alert (runner)

The metrics task judges the free disk of every workgroup VM each round (`metrics.vmdisk.Watch`, the same rule as the
placement, `vmdisk.judge`): `runner.alert vm_disk_low vm_id= wg_id= disk_free_mib= disk_total_mib= min_mib=` when a VM
falls below the minimum, `runner.metrics vm_disk_ok` when it is above again; the gauges
`agent_runner_vm_guest_disk_free_bytes`, `agent_runner_vm_guest_disk_min_free_bytes` and `agent_runner_vm_disk_low`
(`vm`, `wg`), and the Grafana rule `agent-runner-vm-disk-low` (critical, 5 minutes: the guest frees space itself
first, so a VM that stays low holds live data or data the host can still save and needs a person, runbook
[vm-disk-full.md](../runbooks/vm-disk-full.md)).

### 3. What leaves the guest, and when (guest)

An ended session (`stopped`, `failed`) is **released** once the host holds its final state:

- a main session when a context export of it that began after its end was handed out to its last byte, or found
  nothing to save (`state_conflict`: no complete turn) - `SessionManager.saved`, recorded in memory and in the
  session's meta file (`saved_at`; a meta file the full disk refuses is kept in memory and written by a later export);
- a subagent at its end: a child has no checkpoint (ADR-072), nothing reads its sandbox after its end, and its results
  reached the host through the journal while it ran.

"Final state" is what the host can hold of the session.
Since the ADR-072 addendum of 2026-12-12 the host holds the
workspace in no case: every complete export leaves it out (the hub stores no copies of code, rule E-67) and releases
the session - the host holds its conversation, and a later session of the task restores it and checks its branches out
from git (`workspace_from_git`/`workspace_unsaved`).
Before, only an export whose workspace was left out
(`omitted_too_large`: above `CONTEXT_WORKSPACE_MIB`, or entries left out, ADR-072 §2) did, and a later session took
its files from the task's branch (`workspace_omitted`, 05-runner.md §6.6).
Such a workspace goes with the session, an hour after the export
instead of seven days after the end; nothing read it in those seven days, and keeping it would keep exactly the
largest workspaces, the ones that fill a disk.
The manual step of the runbook for VMs of an older guest is stricter
and leaves these to their seven days.

The cleanup of the control process (every 60 s instead of hourly) removes the directories, harness file and user of
a released session `SAVED_GRACE_SECONDS` (1 h) after its release.
While less than `DISK_PRESSURE_FREE_FRACTION` (30 %)
of the file system is free for the sessions (`f_bavail`) it removes released sessions already
`PRESSURE_SETTLE_SECONDS` (15 min) after their release, oldest end first, measuring again after each removal and
stopping once 30 % are free.
The settle time covers the runner's whole retry window of a checkpoint that failed after
its export (`contexts.checkpoint`: 8 attempts, 5 s doubling, the last about 635 s after the first), so a released
directory is never gone while the runner may still need it.
Never removed for age below 7 days or for pressure: a
session that runs or is `suspended` (its resume on the same VM uses its directories), and an ended main session whose
final state the host does not hold - its final checkpoint is still due, or it is the main orchestrator's, which has
none (05-runner.md §17.6). 7 days after its end every ended session goes, as before (the backstop for these).
An end
the full disk refuses to record (`_mark_stopped`) is kept in memory, and an ended session without a known end counts
as ended when the cleanup first sees it (written to its meta file once the disk takes it), so no ended session stays
forever.
A disk that stays short is logged (`disk short after cleanup: removed= not_saved=`).

*Added by [ADR-776](776-a-closed-task-leaves-nothing-on-the-runner.md): the ended sessions of a closed task go at once
when the runner wipes the task (control action `purge`, with their rows in the journal database); the rules above
remain for every other ended session.
A guest the runner cannot ask (a stopped VM, an older golden) keeps the wipe of
the task waiting until it can.*

The guest's threshold (30 % of 20 GiB writable, about 7 GiB as the runner measures it) lies above the runner's minimum
(5 GiB), so the guest frees space before the placement closes the VM; the runner's minimum is the line no new session
crosses.

### 4. A full VM recovers by itself

The room is measured anew before every placement, so a VM that the guest brought back above the minimum takes
sessions again - no operator step, no cordon to lift.
A running VM whose disk stays short (only live data or data the
host can still save) keeps its sessions, takes no new one and drains like a closed VM; once its last session ended it
stops (`VM_IDLE_SECONDS`) and, when its golden is outdated, moves to the newest golden by the existing path (ADR-093).

Limit: the disk is measured only on a running VM.
A stopped VM is restarted for a session without a disk check (step
3 and a preferred stopped VM, 05-runner.md §3.3), as for RAM and load, which a restart renews; its disk does not
renew.
The case is narrow: a VM stops only after `VM_IDLE_SECONDS` without an active session, by then its guest has
released the ended sessions whose final state the host holds (one hour after their export), and after the restart its
cleanup runs within a minute; what stays are suspended sessions and ended ones not saved yet.
A session placed on such
a VM before that can still fail at once, and the next placement measures the running VM and passes it over.
A
measurement after the restart, before the session is placed, would close this gap and is left to a follow-up.

### 5. The size stays 20 GiB

Measured on the incident VM, in GiB: full for the sessions means 19 GiB in use (20 GiB less root's 1 GiB), of which
14.9 GiB (16 GB) were session directories, so the guest system takes about 4.1 GiB; 0.2-0.5 GiB per live session (18
live sessions, 2.8 GiB); about 0.1 GiB per ended session (117, 12.1 GiB).
With §3 the ended sessions of the last hour
(about 4-10 at 100 per day, at most about 1 GiB) replace those 12.1 GiB: about 7.9 GiB in use on a busy VM.
That
leaves about 12.1 GiB free as the runner measures it and 11.1 GiB writable for the sessions; the guest starts to free
space below 6 GiB writable (30 %), so a busy VM has about 5 GiB of growth before the guest frees anything and about
7 GiB before the placement closes it (5 GiB measured).
That is enough; the disk was full because of the retention, not
because 20 GiB is too small.
A larger default was not chosen: the hub's scheduler counts 20 GiB of host disk for a new VM
(`agent_hub.scheduler.core.NEW_VM_DISK_MIB`), and the billing prices every running VM's configured disk
(`billing.meter.vm_disk_gib`), so a larger `VM_DISK_GIB` would refuse placements the hub expects and double the disk
part of every session's consumption without a measured need.
An operator who sees `vm_disk_low` with only live data
(large workspaces) raises `VM_DISK_GIB` for that device; it applies with the next golden build.

## Consequences

- The guest of the change is a new golden (`contract_changes/ADR-539.json`, no contract part): devices build it at the
  update (`install.root.ensure_golden` compares the guest version), and the VMs of the older golden take no new task
  (05-runner.md §3.3) and move to it as they drain (ADR-093).
- The runner side (§1, §2) acts on every VM at once after the runner update, also on VMs of older goldens: a full VM of
  the incident takes no session that may go elsewhere, whether it is cordoned or not.
- A VM of an older golden does not clean up by pressure (its guest keeps the 7 days).
  A full one keeps its live
  sessions; their checkpoints fail while the disk is full, so the golden switch holds it (`checkpoint_due`).
  The
  runbook names the one manual step for such a VM (remove the ended sessions of its guest that ended more than an hour
  ago and whose final checkpoint is complete); it is needed only until those VMs are gone.
- An ended main session whose export the host refused for its content (`size_exceeded`) is not released and stays 7
  days, as before; the runner never asks for it again, so keeping it costs disk but loses nothing.
- Not chosen: a call from the runner to the guest that confirms the checkpoint is cached (a new guest contract and a
  second state on both sides for what the complete hand-out and the settle time over the whole retry window already
  say); a fixed number of ended sessions per VM (a count without a measured reason); removing ended sessions at once
  at their end (the final export comes after the end); suspended sessions (their resume on the same VM is the fast
  path, ADR-072 §1); an automatic cordon of a VM short of disk (the room check is the existing mechanism for "takes no
  new session", and it lifts itself).
