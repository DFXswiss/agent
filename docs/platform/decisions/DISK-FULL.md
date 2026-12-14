# DISK-FULL – decisions (the full VM disks of 2026-12-03; ADR-539)

Observed (production, 2026-12-03, read-only measurements):

- From about 14:00 local time 102 session starts and resumes on one platform device failed with `sandbox_failed`, all
  on one workgroup VM (golden 2.1.330-0.33.0, up about 7 h, disk 20 GiB) whose root file system was 100 % full
  (0 bytes free).
  On a second device 14 failures, all on one VM of the same golden, also 100 % full.
  A third VM on
  the first device had 548 KB free, one of an older golden 3.4 MB.
- The guest of the full VM logged `agent-guest-control: journal checkpoint failed: OperationalError` every 5 s and
  `handler POST /v1/sessions/{id}/context/export failed ... OSError: [Errno 28] No space left on device` for the
  scratch file of the export next to the session: the context checkpoints of the sessions still on the VM failed too.
- `/srv/sessions` held 16 GB in 136 session directories; by the runner's state: `stopped` 101 (10.8 GB), `failed` 16
  (2.2 GB), `working` 9 (1.6 GB), `suspended` 7 (0.9 GB), `idle` 2 (0.5 GB).
- The placement logged `fits=yes` for the VM again and again: it measured RAM and load only.
  An operator stopped the
  failures with `agent-runner vm cordon` on the full VMs.

Causes:

1. **Retention without a reader.**
   The guest removed an ended session's directories 7 days after its end
   (`RETENTION_SECONDS`, GST-02 no. 21, chosen before context checkpoints existed).
   At about 100 sessions per VM and day
   and about 110 MB per ended session that is about 75 GB; the VM had 20 GiB.
   Since ADR-072 nothing reads those
   directories after the final checkpoint.
2. **The placement did not look at the disk.**
   Every guest reports `disk_used_bytes`/`disk_total_bytes` of its root
   file system in `GET /v1/metrics`; `vm.room` read only the memory and the load of the same answer.
3. **No alarm.**
   The runner's VM disk metric is the host's allocated blocks of the disk file, which never shrinks and
   says nothing about the free space inside; there was no gauge or alert of the guest's free disk.

Decisions (details and reasons in [ADR-539](../adr/539-runner-vms-never-run-out-of-disk.md)):

1. **Placement** passes a VM whose guest has less than `VM_DISK_FREE_MIN_MIB` (5120) free over as `disk`, for every
   golden (the runner reads the existing metric); only what exists on that VM alone stays there.
2. **Alert**: `runner.alert vm_disk_low` when a VM falls below, gauges `agent_runner_vm_guest_disk_free_bytes`,
   `agent_runner_vm_guest_disk_min_free_bytes`, `agent_runner_vm_disk_low`, Grafana rule `agent-runner-vm-disk-low`
   (critical, 5 min).
3. **Guest retention** by what the host holds: an ended session leaves an hour after its final export (a subagent at
   its end), under disk pressure 15 minutes after it (the runner's whole checkpoint retry window), oldest first; never
   live data or data the host can still save (a workspace a complete export left out goes with its session); 7 days
   stay as the backstop.
4. **Recovery** needs no step: the room is measured before every placement.
5. **Size**: `VM_DISK_GIB` stays 20 - the retention filled the disk, not its size.

Rollout: the runner update applies decisions 1 and 2 to every VM at once; decision 3 comes with the new golden the
update builds.
The VMs of the incident run the older guest: they take no session that may go elsewhere (decision 1,
and as VMs of an older golden take no new task), and the one manual step to free them is in
[runbooks/vm-disk-full.md](../runbooks/vm-disk-full.md) section 2.
