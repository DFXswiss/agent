# DISK-SERIES – contract changes

Owner order of 2026-12-19 (#1865): every device and every VM has its disk measured, stored and logged beside its CPU and
RAM.
`docs/platform/spec/08-monitoring.md` section 1, 02-data-model.md section 2.8.
Storage: hub migration `20261219200000_disk_series.sql` (the disk columns of `metric_sample`, the disk rollups and the
same columns in the removal archives; additive).

Why: no work VM sample since 2 December carried `disk_used_bytes` (2,037,845 samples of 44,935 work VMs).
The runner read
a work VM's disk only from the host (the allocated blocks of its disk file), which lies in its slot account's home of
mode 0700, so the read failed every time and the sample said nothing, not even why.
The isolation stays: the runner never reads into a slot home, and it starts no further process on macOS for the disk
(E-96, ADR-2020).
The guest is asked instead (`agent_runner.metrics.guestdisk`), in the call the CPU read of a work VM already makes; the
host's figure of a work VM in a slot account's home stays the explicit gap `no_permission` until the launcher of
ADR-2020 reads it with `fstatat`.

## Metric samples: the disk reads and the guest's file systems (additive)

`outbox/objects.json#/$defs/metric_sample` and `api/objects.json#/$defs/metric_sample` (the live `metrics` frames) get
optional properties; the lists of many entities - the monitoring overview's `latest` (`GET /v1/monitoring/overview`)
and the platform overview (`GET /v1/platform/fleet`) - carry none of them, so their answers take no more work (ADR-1191),
and the series serve the disk's history:

- `disk_host_probe`: the host's read of the entity's disk (`disk_used_bytes`): `ok`, `no_permission` (the runner may not
  read the file: a work VM in a slot account's home), `not_running`, `failed`; null for a session and from an older
  runner.
- `disk_avail_bytes` (device): what can still be written on the volume of the VM storage, beside `disk_used_bytes`
  and `disk_limit_bytes` (one `statvfs`, on macOS and Linux; a device without a Lima home reads the volume that home
  would lie on); `host_work_total_bytes`, `host_work_used_bytes`, `host_work_avail_bytes` (device): the work VMs' volume
  while it has a limit of its own, apart and never added to the container's figures.
- `disk_guest_probe` (vm and workvm): the read of the guest's file systems over its control channel - one bounded
  `stat -f`, no file content, no scan: `ok`, `task_unreadable` (the root was read, the task volume a work VM must have
  was not: the root's figures are kept), `not_running`, `timeout`, `failed`, `no_channel`.
- `guest_root_total_bytes`, `guest_root_used_bytes`, `guest_root_avail_bytes` (what a process without root's reserve can
  still write, `f_bavail`), `guest_root_inodes_free`: the guest's root file system.
- `guest_task_total_bytes`, `guest_task_used_bytes`, `guest_task_avail_bytes`, `guest_task_inodes_free` (workvm only):
  the task volume (`/workspace`) when it is a file system of its own - never the root again, never a bind mount again.
  On the host `/var/lib/workvm-task` preallocates that volume (13-work-vm.md); the host's figures and the guest's are
  reported apart and never added.

A disk reading that breaks its rules - guest figures without an `ok` or `task_unreadable` read, a root without its
total and used bytes, a task volume outside a work VM, used or available bytes above the total, a device's volume
figures on another entity - is stored as a gap on that sample alone, with the status `failed` (the guest's read of a VM,
the host's read of a device whose volume figures were dropped): the sample's CPU and RAM and the rest of the item are
kept, so one bad reading never costs a batch.
Only a guest read status on an entity that is no VM is refused, as a wrong form; a host read status on a session is
dropped.
The live frames carry the read statuses and only the figures that were read: a figure absent beside a
status other than `ok` is the gap with its reason; a sample without any status (an older runner) is a gap as well,
never a zero.
A workgroup VM's guest reports its root's total and used bytes today; its available
bytes and free inodes stay absent until its own `GET /v1/metrics` carries them (the guest's slice, a linked pull
request).

An older runner sends none of the properties; an older hub refuses a `metrics` item that carries them
(`request_invalid`), so the hub is rolled out before the runner.

## Rollups and series (additive)

The 5-minute rollups keep the peak used bytes (`guest_root_used_bytes_max`, `guest_task_used_bytes_max`), the lowest
available bytes and free inodes (`guest_root_avail_bytes_min`, `guest_task_avail_bytes_min`,
`guest_root_inodes_free_min`, `guest_task_inodes_free_min`, `disk_avail_bytes_min`, `host_work_avail_bytes_min`) and
the coverage of the bucket: how many samples carried the disk (`disk_probed`: a VM's guest read, a stopped VM's host
read, a device's volume read) and how many samples of a device or VM did not (`disk_missing`, an older runner's sample
without any status included).
Peaks, low watermarks and gaps survive compaction.
`GET /v1/monitoring/series` and `get_metrics` serve them as the series `guest_root_used_bytes`, `guest_task_used_bytes`
(peaks), `guest_root_avail_bytes`, `guest_task_avail_bytes`, `guest_root_inodes_free`, `guest_task_inodes_free`,
`disk_avail_bytes`, `host_work_avail_bytes` (low watermarks) and `disk_coverage` (`disk_probed` over both counts; a
point without a sample, or of buckets rolled up before this change, has none).
