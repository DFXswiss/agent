# ADR-541: A workgroup VM whose disk is full takes no session; the runner removes ended and moved workspaces

Status: Accepted (2026-12-03)

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-05](../KONZEPT.md#e-05), [E-02](../KONZEPT.md#e-02)
- Deviates from DESIGN.md: no
- Summary: The room check of a workgroup VM also measures the free disk of its guest (the same `GET /v1/metrics` answer): a VM below 2 GiB plus the 5 % root reserve is passed over as `disk`, and one stopped with a short disk is replaced rather than restarted once its sessions may move. The runner asks the guest every 10 minutes to remove the sandboxes of sessions that ended (after an hour) or moved to another VM, never one of a session living on the VM and never one of a main session without a complete checkpoint. A start or resume the guest refuses while the disk is short fails `vm_disk_full` instead of `sandbox_failed`; the free disk is a metric with an alert, and a checkpoint postponed or dropped on a full disk says so

Amends [ADR-075](075-resource-choice.md) section 4 (the room check of addendum 2 and the order of the choice) and
[ADR-093](093-workgroup-vms-follow-the-golden.md) (the replacement of a stopped VM uses its rule of movable sessions), with
[E-19](../KONZEPT.md#e-19) (exclude the class, not the case), [E-05](../KONZEPT.md#e-05) (what is missing is done, not
explained) and [E-02](../KONZEPT.md#e-02) (say clearly instead of failing silently).

## Context

The finding of 2026-12-03 on a runner device (runner at develop b7ecdeb6):

- From 13:35 to 14:24 UTC every new session of the DFX workgroup placed on `vm-293647c4` (12 vCPU, 8 GiB, 20 GiB disk)
  failed `start_failed reason=sandbox_failed` - about 40 that afternoon, 73 since the night before. Inside the VM:
  `/dev/vda1 19G 19G 0 100% /`, `/srv/sessions` 16 GB. The placement kept choosing it
  (`runner.vm.placement ... reason=preferred fits=yes available_mib=4973 need_mib=466 load_pct=1`): the room check
  (HOT-32) looked at memory and load only. A second VM of the device was at 100 % as well.
- About 280 sandbox directories lay in `/srv/sessions` of the two full VMs; 193 of them belonged to sessions that had
  ended more than two hours before - 166 subagents (no checkpoint, ADR-072) and 27 main sessions whose newest
  checkpoint was complete - together about 22 GB, and further ones to sessions that had moved to the other VM. The
  guest keeps an ended sandbox 7 days (`agent_guest.sessions.RETENTION_SECONDS`) and a `suspended` one for good: it
  cannot tell which of them still matter. With 300-560 MB per session a 20 GiB VM fills within a day.
- The user saw `sandbox_failed`, nothing about the disk. Checkpoints of sessions on the full VMs were refused
  `unavailable` (the guest stages the archive on that disk) and 27 were dropped within an hour after their eight
  attempts, again without a word of the disk - and a VM whose sessions have no complete checkpoint cannot be replaced
  (`vm replace`, ADR-093).
- A third VM was at 100 % with nothing of that kind below `/srv/sessions`; its guest refused the operator's root (it
  booted before `AGENT_GUEST_OPERATOR_ROOT`, ADR-465 addendum), so it could not even be looked at.

## Decision

1. **Disk is part of the room.** `vm.room.judge` reads the free disk of the guest's root file system from the answer it
   already reads (`disk_total_bytes - disk_used_bytes` of `GET /v1/metrics`; `/srv/sessions` lies on it) - no new
   channel. A VM has room only while that stays at least `disk_need_mib`: `DISK_SESSION_MIB` 2 GiB - one more session's
   workspace (measured 300-560 MB) and the staging of one checkpoint export or restore (the guest writes the archive in
   part files on that disk) - plus `DISK_ROOT_SHARE` 5 % of the file system, the ext4 blocks reserved for root, which
   the guest reports as free but a session user cannot write. On a 19 GiB disk that is 3021 MiB (about 84 % used). Such
   a VM is passed over as `disk` (a new result of `agent_runner_vm_room_checks_total`, logged like `full` in
   `runner.vm.placement passed_over=` and with `disk_free_mib= disk_need_mib=` in `runner.vm.session_room`). A VM that
   cannot be measured has no room, as before (HOT-32): its disk is unknown in the same way as its memory.
2. **A stopped full VM is not restarted for a new task.** The disk last measured is noted per VM (`note_disk`: every
   room check, every failed start, and the metrics task, which measures every running VM each round). A VM stopped with
   a short disk is replaced by a new VM in step 3 of the choice when its sessions may move (the golden switch's rule,
   `_movable`; log `vm.disk_replaced`), else passed over as `disk` and left for its own sessions; a session that may
   leave it as its preference does (`_stays`, like a closed VM, ADR-075 addendum 10). That is the way out for a full VM
   the runner cannot clean: it takes no new session, it stops when idle (`idle_pass`) and is then replaced.
3. **The runner removes the sandboxes it no longer needs.** The guest gets the control action `remove`
   (`POST /v1/sessions/{id}/control`): the sandbox of a `stopped`, `failed` or `suspended` session goes at once, a
   `suspended` one is forgotten so the same ID may be created there again (a restore that brings it back); every other
   state is `state_conflict`. `vm.workspaces` (task `vm-idle`, every 10 minutes) asks each running VM whose guest knows
   the change (`Change("ADR-541")`, ADR-491) to remove the sandboxes of
   - sessions that ended on it at least one hour ago (the final checkpoint is taken meanwhile, a failure can still be
     looked at; a disk fills in hours) and at most 7 days ago (the guest removes older ones itself), and
   - sessions its guest reports `suspended` whose row names another VM, or that ended meanwhile,

   but never of a session the runner does not know or that lives on the VM, and never of a main session whose newest
   checkpoint is not complete (`Retire.checkpoints`: due, dropped, missing, incomplete or impossible) - its workspace may
   be the only copy. A subagent has no checkpoint; once it ended or moved its workspace is read by nobody again. Each
   pass logs `runner.vm.workspaces vm_id= removed= failed= kept= [held=] [more=]`.
4. **A full disk is named.** A start or resume whose sandbox or credential the guest refuses while the VM's disk is
   short (measured right after the refusal) fails `vm_disk_full` (a new session failure reason; its details add the VM
   and its free disk; the attention record shows it as `guest_error`, and the hub's automatic next attempt, ADR-371,
   lands elsewhere because of point 1). A checkpoint postponed while the disk is short names it
   (`vm_disk=full disk_free_mib=`), and its drop writes `runner.alert checkpoint_dropped ... reason=vm_disk_full`.
5. **The operator learns of it before tasks fail.** `agent_runner_vm_guest_disk_free_bytes{vm,wg}` and
   `agent_runner_vm_guest_disk_short{vm,wg}`; `runner.alert vm_disk_low` once when a VM's disk becomes short; the
   Grafana alert `agent-runner-vm-disk-low` (warning) after 15 minutes - longer than one removal pass, so it fires only
   for a VM the runner could not bring back.

## Consequences

- A VM at 84 % disk takes no new session, while its sessions go on; sessions that started there keep their room.
- The disks of the workgroup VMs hold the sandboxes of living sessions and of the last hour; a VM that stays full holds
  resting sessions without a complete checkpoint or something outside `/srv/sessions`, and the alert names it.
- `remove` reaches only VMs of a golden with the change; until they drain to it (the golden switch, ADR-093) the older
  VMs keep the guest's retention, but points 1, 2, 4 and 5 hold for them at once.
- Sizing stays: 20 GiB (`VM_DISK_GIB`) holds a dozen and more living sessions of the measured size next to the system;
  the full disks came from sandboxes nobody removed, and there is no fixed number of sessions per VM (ADR-075 addendum
  2) - the disk is now one of the measured limits.
- Roll-out: the hub first (it refuses a transition with the unknown reason `vm_disk_full`), then the runners.

## Alternatives considered

- **A shorter retention in the guest alone.** The guest does not know whether a session's checkpoint is complete or
  whether a `suspended` session moved: it would either keep the moved ones or remove the only copy of a resting one.
- **Deleting directories over `limactl shell` with the operator's root.** Not every guest has it (the third VM of the
  finding), it bypasses the guest's own records, and the guest's API is the runner's channel into the VM.
- **Larger disks.** They move the day the disk fills, not the cause; and a VM's disk does not grow (ADR-075 addendum 3).
- **A doctor check.** The disk of a VM is a fact of the running daemon (its metrics task measures it every round): a
  metric with an alert and a log line reach the operator without anyone running a command.
