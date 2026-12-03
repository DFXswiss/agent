# ADR-539: Runner VMs never run out of disk, and a VM short of disk takes no session

Status: Accepted (2026-12-03)

- [KONZEPT](../KONZEPT.md): [§3](../KONZEPT.md#k-3), [Idee 39](../KONZEPT.md#k-idee-39), [Idee 40](../KONZEPT.md#k-idee-40)
- Deviates from DESIGN.md: no
- Summary: The placement measures the free disk of a running workgroup VM next to its RAM and load and passes a VM below `VM_DISK_FREE_MIN_MIB` (4 GiB) over as `disk`, with an alert; the guest removes an ended session's directories an hour after the host got its final state and at once under disk pressure, oldest first and never live or unsaved data, so a full VM frees itself and takes sessions again; the VM disk is 40 GiB

## Context

The incident of 2026-12-03 (record: [decisions/DISK-FULL.md](../decisions/DISK-FULL.md)):

- From about 14:00 local time 102 session starts and resumes on one platform device failed with `sandbox_failed`, all
  on one workgroup VM (golden 2.1.330-0.33.0, up about 7 h, disk 20 GiB) whose root file system was 100 % full
  (0 bytes free); on a second device 14 more on one VM of the same golden, also full. A third VM had 548 KB free,
  one of an older golden 3.4 MB. The guest's journal checkpoint failed every 5 s (`OperationalError`) and the context
  exports of the sessions still on the full VM failed with `ENOSPC` in the scratch file they write next to the
  session. An operator stopped the storm with `agent-runner vm cordon`.
- `/srv/sessions` held 16 GB in 136 session directories: `stopped` 101 (10.8 GB), `failed` 16 (2.2 GB), `working` 9
  (1.6 GB), `suspended` 7 (0.9 GB), `idle` 2 (0.5 GB) - about 110 MB per ended session.
- The guest kept every ended session 7 days (`RETENTION_SECONDS`, GST-02 no. 21). At about 100 sessions per VM and
  day the 7 days are about 75 GB; a VM of 20 GiB was full within hours.
- The placement (`vm.room`, HOT-32) measured RAM and load, not the disk: every new session went to the full VM and
  failed at once. The guest reports its root file system in every `GET /v1/metrics` (`disk_used_bytes`,
  `disk_total_bytes`) - also the guests of the old goldens - but nothing read it.

What the 7 days were for: GST-02 chose them before context checkpoints existed (ADR-072). Since ADR-072 nothing reads
an ended session's directories: a `stopped` or `failed` session never starts again (a new request for it is
`state_conflict`), a later main session of the task restores the task's newest checkpoint into a new sandbox, and
the runner takes the final checkpoint of a main session when the guest reports `stopped` or `failed` (05-runner.md
§6.6). The host keeps what matters - the checkpoints (`<home>/contexts/`, the hub), the journal records (acknowledged
into the runner's store before the guest prunes them, and stored apart from the session's directory), and the
transcript as `session.output`/`session.tool` events. KONZEPT idea 39 says the same: at the end the sandbox is freed,
logs, results and context are kept. The 7 days were a buffer without a reader.

## Decision

### 1. A VM short of disk takes no session (runner)

The room of a running workgroup VM (05-runner.md §3.3.1) gets a third resource: the free space of the guest's root
file system (`disk_total_bytes - disk_used_bytes` of the same answer) must be at least `VM_DISK_FREE_MIN_MIB`
(setting, default 4096, 256-1048576). Below it the VM has no room whatever its RAM and load (`vm.room.Room.disk_low`);
the placement passes it over as `disk` (`passed_over=<vm>:disk`, `agent_runner_vm_room_checks_total{result="disk"}`),
also as a preferred VM, with the rules of a full VM (HOT-48: a session tied to it stays, any other one moves). The log
of every room check names `disk_free_mib=` and, below the minimum, `disk=low`. 4 GiB leaves room for the workspaces of
the sessions there and of a new task and for the scratch file of a context export (up to `CONTEXT_WORKSPACE_MIB`).
This holds for the VMs of every golden, as every guest reports its disk.

### 2. The alert (runner)

The metrics task judges the free disk of every workgroup VM each round (`metrics.vmdisk.Watch`, the same rule as the
placement): `runner.alert vm_disk_low vm_id= wg_id= disk_free_mib= disk_total_mib= min_mib=` when a VM falls below the
minimum, `runner.metrics vm_disk_ok` when it is above again; the gauges `agent_runner_vm_guest_disk_free_bytes`,
`agent_runner_vm_guest_disk_min_free_bytes` and `agent_runner_vm_disk_low` (`vm`, `wg`), and the Grafana rule
`agent-runner-vm-disk-low` (critical, 5 minutes: the guest frees space itself first, so a VM that stays low holds only
live or unsaved data and needs a person, runbook [vm-disk-full.md](../runbooks/vm-disk-full.md)).

### 3. What leaves the guest, and when (guest)

An ended session (`stopped`, `failed`) is **released** once the host holds its final state:

- a main session when a context export of it that began after its end was handed out to its last byte, or found
  nothing to save (`state_conflict`: no complete turn) - `SessionManager.saved`, recorded in memory and in the
  session's meta file (`saved_at`; a meta file the full disk refuses is kept in memory and written by a later export);
- a subagent at its end: a child has no checkpoint (ADR-072), nothing reads its sandbox after its end, and its results
  reached the host through the journal while it ran.

The cleanup of the control process (every 60 s instead of hourly) removes the directories, harness file and user of
a released session `SAVED_GRACE_SECONDS` (1 h) after its release. While the file system of the sessions has less than
`DISK_PRESSURE_FREE_FRACTION` (a quarter) of its size free it removes released sessions already
`PRESSURE_SETTLE_SECONDS` (5 min) after their release, oldest end first, measuring again after each removal and
stopping once a quarter is free. The runner seals and caches an export within seconds of receiving it, and its first
retries of a failed one (5 s, doubling: six of them within the 5 minutes) fall inside the settle time. Never removed for age below 7 days or for pressure: a session
that runs or is `suspended` (its resume on the same VM uses its directories), and an ended main session whose final
state the host does not hold - its final checkpoint is still due, or it is the main orchestrator's, which has none
(05-runner.md §17.6). 7 days after its end every ended session goes, as before (the backstop for these). A disk that
stays short is logged (`disk short after cleanup: removed= not_saved=`).

The guest's threshold (a quarter: 10 GiB of 40, 5 GiB of 20) lies above the runner's minimum, so the guest frees
space before the placement closes the VM; the runner's minimum is the line no new session crosses.

### 4. A full VM recovers by itself

The room is measured anew before every placement, so a VM that the guest brought back above the minimum takes
sessions again - no operator step, no cordon to lift. A VM whose disk stays short (only live or unsaved data) keeps
its sessions, takes no new one and drains like a closed VM; once its last session ended it stops (`VM_IDLE_SECONDS`)
and, when its golden is outdated, moves to the newest golden by the existing path (ADR-093).

### 5. The size

Measured: about 110 MB per ended session, 0.2-0.5 GB per live one, up to `CONTEXT_WORKSPACE_MIB` (4 GiB) for one
workspace a session may legitimately build; the guest system about 5 GB. With §3 the ended sessions of the last hour
(about 4-10 at 100 per day) and the live ones (the incident VM: 18, 3 GB) need about 10 GB beside the system; one or
two large workspaces (a dependency install, a build) add several GB. 20 GiB left too little room above the minimum, so
`VM_DISK_GIB` becomes 40: the disk file is sparse, the host holds only what the guest wrote, and the device admission
checks the host's free disk before each new VM (05-runner.md §3.8). The size is the golden's (a clone shares it): it
applies with the next golden build; VMs of older goldens keep 20 GiB and §1 and §3 protect them.

## Consequences

- The guest of the change is a new golden (`contract_changes/ADR-539.json`, no contract part): devices build it at the
  update (`install.root.ensure_golden` compares the guest version), and the VMs of the older golden take no new task
  (05-runner.md §3.3) and move to it as they drain (ADR-093).
- The runner side (§1, §2) acts on every VM at once after the runner update, also on VMs of older goldens: a full VM of
  the incident takes no session any more, whether it is cordoned or not.
- A VM of an older golden does not clean up by pressure (its guest keeps the 7 days). A full one keeps its live
  sessions; their checkpoints fail while the disk is full, so the golden switch holds it (`checkpoint_due`). The
  runbook names the one manual step for such a VM (remove the ended sessions of its guest that are older than an hour);
  it is needed only until those VMs are gone.
- An ended main session whose export the host refused for its content (`size_exceeded`) is not released and stays 7
  days, as before; the runner never asks for it again, so keeping it costs disk but loses nothing.
- Not chosen: a call from the runner to the guest that confirms the checkpoint is cached (a new guest contract and a
  second state on both sides for what the complete hand-out and the settle time already say); a fixed number of
  ended sessions per VM (a count without a measured reason); removing ended sessions at once at their end (the final
  export comes after the end); suspended sessions (their resume on the same VM is the fast path, ADR-072 §1).
