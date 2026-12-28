# ADR-112: Tests run in a VM of their own

Status: Accepted (2026-11-30)
Amended 2026-12-28 by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md): a reviewer of another program than its task's runs in a second fresh VM of the task, on another device.
Amended 2026-12-26 by [ADR-796](796-calm-pages.md#amendment-2026-12-26-explanations-stand-behind-the-i-symbol): the explanation of the checkbox (section 2) stands behind the i symbol.

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-04](../KONZEPT.md#e-04), [E-25](../KONZEPT.md#e-25), [E-26](../KONZEPT.md#e-26)
- Deviates from DESIGN.md: no
- Summary: Tests run in a VM of their own: a workgroup marked "test workgroup: a VM of its own per task" (`vm_per_task`, set with the workgroup's placement, `agent-platform wg placement --vm-per-task on`, the workgroup screen) runs every task in a fresh VM of the current golden that no other session shares;
  the hub marks such sessions `vm_dedicated`, the runner makes the VM for the task (`runner.vm.dedicated_task_id`) and deletes it once no session of the task lives on it; the release's operational test runs in such a workgroup

Implements the requirement of HOT-38 "tests gehören doch in eine eigene VM" and [E-19](../KONZEPT.md#e-19) (exclude the
class: no test runs on what earlier work left behind), with [E-04](../KONZEPT.md#e-04) and
[E-26](../KONZEPT.md#e-26) (the setting is a command as well as a control on the screen) and
[E-25](../KONZEPT.md#e-25) (no new protective checks).
Builds on ADR-075 (resource choice), ADR-093 with its addendum
HOT-38 (VMs follow the golden, minimum guest stand) and ADR-080 (closing a task ends its work VMs).

## Context
- The release's operational test runs as an ordinary task of the test account in that account's workgroup.
  Like
  every task it took the workgroup's long-lived session VM (ADR-075 section 4: a running VM with room first).
  After
  release 37 that VM still ran a guest of 2026-11-24 that the new runner no longer served, and the test failed
  without saying why (HOT-38).
- A test should see exactly what a new workgroup sees: the current golden, an empty VM, no sessions of other tasks
  beside it, nothing left over from earlier runs.
  A shared VM gives none of this, and moving it to the newest golden
  (ADR-093) waits for its other sessions.

## Decision

### 1. The setting: "Test workgroup: a VM of its own per task"
A workgroup can be marked as a **test workgroup** (`vm_per_task`).
Every task of it - the operational test of a
release and any other - runs in a fresh VM of the current golden that it shares with no other session and that is
deleted after the task.
Without the mark nothing changes.

### 2. Where it lives and how it is set: with the workgroup's placement
The mark answers the same question as the workgroup's default device and VM (ADR-075 section 6): *where do the tasks
of this workgroup run*.
It therefore goes the same way, and nothing new is invented:

- **Hub:** table `hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at)` (migration 0048; a table of its own because
  `wg_placement` exists only while a device is chosen, and `hub.wg` is a projection of the membership log).
  It is set
  with the existing `PUT /v1/workgroups/{wg}/placement` (optional `vm_per_task`; absent: unchanged), read with
  `GET …/placement` and `GET /v1/workgroups/{wg}`, audited with the default as `wg.placement` (`vm_per_task` in the
  detail).
  The right is the placement's: `wg:write`.
  *Rejected:* a new route and audit action (more surface for the
  same decision), a setting of the signed workgroup settings (they are end-to-end encrypted, so the hub could not
  mark the sessions - and the mark is placement data, not content), a per-task flag (a test workgroup is a property
  of the workgroup; a person creating a task should not have to remember it).
- **Device state:** every session of a test workgroup carries `vm_dedicated: true`; it gets no `vm_id_pref` (a chosen
  VM would be shared).
  Its fresh VM goes through the device's admission like every new workgroup VM (05-runner.md
  section 3.8), but not through the room check of a shared VM (section 3.3.1): it never takes a running VM.
- **Runner:** `VmManager.ensure_vm(dedicated=<task>)` takes a VM of `prefer` that was made for the same task (the
  parent's VM for a subagent, the session's own for a resume) when its guest is supported, else a fresh VM of the
  newest golden - from the warm pool or a clone - and records the task on it (`runner.vm.dedicated_task_id`,
  migration 0044).
  No other session ever chooses such a VM, and the golden switch never touches it (it goes with its
  task).
  The pool task deletes it (`dedicated_pass`) once no session on it lives any more - the hub stops the
  sessions of a closed task, so this is the task's end - and it was not used for 5 minutes (a resume names its new VM
  on the session row only once the guest took it); a running one first gets its final checkpoints.
- **CLI:** `agent-platform wg placement --wg <wg> --vm-per-task on|off` (it clears a default device stored before rule E-78, which is never applied; changed by rule E-78 point 6, pull request #960).
- **Web:** the workgroup screen's "Where tasks run" dialog has the checkbox "Test workgroup: a VM of its own per task"
  with one sentence of explanation; the row shows the mark.
  Amended 2026-12-26: that sentence stands behind the i symbol beside the checkbox (criterion C15).

### 3. The operational test
The test account's workgroup is marked as a test workgroup once (`agent-platform wg placement --wg <wg>
--vm-per-task on`, runbook own-device-release / golden-image-release).
From then on every operational test runs on
the current golden in an empty VM, and nothing of it is left on the device afterwards.

## Consequences
- Two test tasks in a row run in two different fresh VMs; after both, none of them is left (runner test
  `test_dedicated_vm.py`).
- A test task costs a VM start (a pool VM in 0.1 s, a clone in about 6 s) and a slot while it runs.
- An older runner ignores `vm_dedicated` and places the session as before; an older web client or CLI leaves the mark
  as it is.
- Remaining risk: a test task whose session stays paused keeps its VM until the task is closed (as a shared VM would
  be kept); the VM idle rule stops it meanwhile.
