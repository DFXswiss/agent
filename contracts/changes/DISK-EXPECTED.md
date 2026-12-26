# DISK-EXPECTED – contract changes

Owner order of 2026-12-26 (ADR-2928): a device takes a session when its CPU, RAM and disk are really free.
The room of DISK-MEASURED.md was the free space less what every disk could take at most, so a device with hundreds of
GiB free took no session.

## Capacity of a heartbeat (additive)

`common.json#/$defs/capacity` gets two optional counters in MiB:

- `disk_container_expected_mib`: what every VM disk that is not deleted is expected to take, summed and rounded up.
  Per disk it is half of what the disk wrote on its own, at least 8 GiB; never more than the blocks it has not allocated yet (at least 2 GiB) and never more than its part of `disk_container_growth_mib`.
  A disk that is not measured counts its whole part of the growth.
- `disk_work_expected_mib`: the same for the disks on a legacy work volume; reported only with `disk_work_free_mib`.

`disk_container_growth_mib` and `disk_work_growth_mib` stay as they are, with one difference: a VM in flight without a row counts with at most 16 GiB, what a start is charged.

## The hub's decision

For a device that reports the counters (`agent_hub.scheduler.diskroom.by_expected`):

- the room of a volume is its free space, less the expected use, less a reserve of a tenth of the container (at least 20 GiB; for the work volume 20 GiB), less what the hub promised since the measurement;
- a new or restarted VM is charged with at most 16 GiB (`START_MIB`) until a measurement holds it, in the need and in the promise; only the build of an image is charged with its whole disk;
- `workvm_disk_reclaim_mib` and `workvm_disk_pool_mib` are no room: the device gives that space back itself while it is short, and its next measurement shows it.

A device without the counters is judged as before.

For every device a new session beside a running VM of its workgroup needs no disk for a further session VM, only for its work VM.

## The placement log

`not_eligible=` names what is short: `full(disk need_mib=… free_mib=…)`, `full(memory need_mib=… free_mib=…)`, `full(slots)` or `full(vm)` instead of `full`.

## Roll-out

The hub first: an older hub refuses a heartbeat that carries the new counters and closes the socket.
No migration, and no minimum runner version rises.
