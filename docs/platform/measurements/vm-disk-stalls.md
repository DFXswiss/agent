# Disk stalls over 100 ms on the test VMs (measurement, 2026-12-27)

All times are UTC.
The tool is `scripts/measure_vm_disk.py`; it runs in the VM.

## Result so far

- The time is lost below the VM.
  In every stall over 100 ms that was traced, requests of the virtual disk itself (device 253:0) took the time between their issue and their completion.
  On the task volume a commit can wait for two of them in a row, its own and that of the journal below the volume's file.
  The VM's own queue and its processor were not the cause: no `queue` event, no pause of the VM, no steal.
- The stalls lie on a grid of about 30 s, the same one on two VMs (seconds :28 and :58 at first, later drifting).
  `launchd` of macOS calls `sync()` every 30 s ([source](https://github.com/darlinghq/darling/pull/3922)).
  The measurement on the device shows such calls of 0.9 to 5.4 s, and its slowest writes lie inside two of them (below).
  How such a call holds up a request of the VM is not known yet.
- Only the large image file stood still.
  A second, small disk of the same VM answered within 2.7 ms at the same time, so neither the VM nor the whole device stopped.
  That disk is read-only, so this does not prove that a small writable disk stays fast.
- The cause of the slow statements on GitHub's hosted runners is not known yet.

## Figures

8 KiB written and `fdatasync` every 5 ms, or 100 commits per second with PostgreSQL's defaults (`fsync`, `synchronous_commit` and `full_page_writes` on).

Test VM, 2 cores, 30 GiB disk, no load, 900 s per row (run `tr-fd9569c6ab91`):

| Measured | Count | p50 ms | p99 ms | Slowest ms | Over 100 ms |
|---|---|---|---|---|---|
| Task volume, no database | 149,502 | 0.648 | 1.617 | 109.9 | 1 |
| Root file system, no database | 162,732 | 0.171 | 0.398 | 101.9 | 1 |
| `/boot`, no database | 162,767 | 0.169 | 0.382 | 107.2 | 1 |
| COMMIT, database on the task volume | 89,791 | 0.611 | 1.534 | 34.1 | 0 |
| COMMIT, database on the root file system | 89,754 | 0.265 | 0.538 | 33.5 | 0 |

The three values over 100 ms are one stall, at 14:30:28; the request of the virtual disk took 107.0 ms.

The same kind of test VM with 10 MiB/s written beside the measurement, 900 s per row (run `tr-610f95e4f459`):

| Measured | Count | p50 ms | p99 ms | Slowest ms | Over 100 ms |
|---|---|---|---|---|---|
| Task volume, no database | 153,481 | 0.497 | 1.223 | 153.7 | 4 |
| Root file system, no database | 163,714 | 0.139 | 0.320 | 154.4 | 4 |
| `/boot`, no database | 163,739 | 0.137 | 0.312 | 153.2 | 4 |
| COMMIT, database on the task volume | 90,157 | 0.708 | 1.710 | 144.7 | 2 |
| COMMIT, database on the root file system | 90,024 | 0.319 | 0.624 | 144.1 | 5 |

The four values of each of the first three rows are the same four stalls.
Without a load no COMMIT took over 100 ms, with it seven did; moving the database to the root file system does not help.
Each of the seven waited for the virtual disk, and all seven lie at the seconds :28 or :58 to :59 of the 30 s grid.

Production hub, about two hours from 13:38:59 (read from its log by an operator): three COMMITs over 100 ms, 110.9, 110.4 and 106.7 ms.
What they waited for was not traced.
Production does have slow commits, so a test database without durability or in memory could hide a real one.

Work VM, 1 core, 15 GiB disk, 10 MiB/s written beside the measurement:

| Measured | Slowest ms | Over 100 ms |
|---|---|---|
| As shipped, three phases of 124 s | 122.7, 281.3 and 64.7 | in two of three phases |
| The VM's disk flushed every second, two phases of 124 s | 96.6 and 144.3 | in one of two phases |
| Writes to the large image file, 480 s | 156.8 | 2 of 89,184 |
| Direct reads of the large image file, 480 s | 154.7 | 2 of 109,251 |
| Direct reads of the small second disk, 480 s | 2.7 | 0 of 109,384 |

Device with 21 running VMs (28 cores, 96 GiB RAM, macOS 27.3), measured once by an operator with the owner's leave, 600 s from about 15:39.
Each row wrote 16 KiB every 5 ms over blocks written before, into a file on the volume of the VM disks:

| Way of writing | Count | p99 ms | Slowest ms | Over 100 ms |
|---|---|---|---|---|
| Page cache of macOS, 64 MiB file | 97,305 | 0.621 | 32.4 | 0 |
| Page cache of macOS, 30 GiB sparse file | 96,993 | 1.079 | 23.2 | 0 |
| Past the page cache, 64 MiB file | 96,768 | 1.606 | 432.5 | 5 |
| Past the page cache, 30 GiB sparse file | 96,674 | 1.602 | 432.5 | 5 |

`launchd` called `sync()` 20 times in that time.
The writes over 85 ms lie at 15:41:02 and 15:47:31 to 15:47:32, inside the calls of 3.6 s and 4.1 s that ended at 15:41:04 and 15:47:34.
Most of the 20 calls held up no write of this measurement for more than 20 ms.

## What was ruled out

- The VM's disk without the page cache of macOS as a repair: on the device exactly those writes stood still.
- The size of the disk file: the large file was no slower than the small one, with and without the page cache.
- Flushes sent by the VM: its trace counts no flush request to the virtual disk.
- The VM's own unwritten data: flushing it every second did not remove the stalls.
- The test setup's databases that are created and dropped per test: commits beside that work took at most 29.5 ms, without it at most 167.7 ms (180 s each).
- The layers of the task volume (dm-crypt and the loop device): the root file system and `/boot`, which lie outside of them, stood still in the same moment.

## What decides the repair

The cause is not removed yet.
A plain write through the page cache of macOS did not stand still, but the VM's requests do, although its disk is attached with that cache.
What has to be known is which kind of request does: one that has to reach the physical disk (a read of a block that is not in the cache, a block never written before) or one that writes to a page `sync()` is just writing out.
