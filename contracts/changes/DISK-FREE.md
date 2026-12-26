# DISK-FREE – contract changes

Owner decision of 2026-12-26 (intern#800, V1 and V2; [ADR-2928](../../docs/platform/adr/2928-a-device-takes-work-by-what-its-disk-really-holds.md)): every device is asked the same question, whether its really free CPU, RAM and disk hold the VM.
The room of DISK-MEASURED.md was the free space less what every disk could take at most, so a device with hundreds of GiB free took no session.

## Capacity of a heartbeat

No counter is added, removed or renamed: `common.json#/$defs/capacity` stays as it is, and the runners of today are judged by the new rule at once.
A heartbeat that still carries `disk_container_expected_mib` or `disk_work_expected_mib`, which a runner of 2026-12-26 sent, is accepted; the hub drops both.
What changes is what the hub reads from the counters:

- `disk_container_growth_mib` and `disk_work_growth_mib` are shown and decide nothing; figures without them are complete.
- `workvm_disk_reclaim_mib` and `workvm_disk_pool_mib` are no room on a device that reports `disk_container_free_mib`: the space counts once the device gave it back and measured it.
- `vm_slots_free`, `vm_slots_total`, `pool_ready`, `sessions_per_vm`, `vms_max`, `vm_pool_cpus` and `vms_queued` decide no placement of a session, a work VM or a test run any more.
- `memory_promised_mib` and `memory_promise_max_mib` bound nothing at the hub.

## The hub's decision

For every device and every workgroup alike (`agent_hub.scheduler.core.Candidate.fit`, `agent_hub.scheduler.diskroom`):

- **CPU:** `cpus * (100 - cpu_use_pct) >= cores of the VM * 100`.
- **RAM:** `memory_measured_free_mib - memory_queued_mib - promised >= RAM of the VM`; a runner that does not report the measured figure is read by `memory_free_mib`.
- **Disk:** `disk_container_free_mib - reserve - promised >= start`.
  The reserve is a tenth of `disk_container_size_mib`, at least 20 GiB.
  The start is the VM's nominal disk, at most 16 GiB; the build of an image is charged its whole disk.
  A work volume with a limit of its own must hold the start as well, with a reserve of 20 GiB.

Promised is what the hub granted, placed or saw created on the device since its measurement (`disk_measured_s`).
A placed session without a VM, and a stopped VM it restarts, counts for at most 120 seconds after its placement.
A figure the device does not report is not judged.

## The placement log

`not_eligible=` names what is short: `full(cpu need=… free=…)` in cores, `full(memory need_mib=… free_mib=…)` or `full(disk need_mib=… free_mib=…)`.

## Roll-out

Hub only.
No migration, and no minimum runner version rises for this change.
